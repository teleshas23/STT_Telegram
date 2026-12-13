"""Async Telegram bot for encrypted Smart Voice Notes with Whisper, Gemma 4, and RAG."""

from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:
    from .auth_tokens import create_web_token
    from .config import AppConfig, get_config, resolve_webapp_url
    from .database import NoteRepository, SchemaMismatchError, create_repository
    from .llm_service import DEFAULT_MODE, PROMPT_MODES, BaseLLMProvider, create_llm_provider
    from .rag_service import LocalVectorIndex, create_rag_index
    from .rate_limiter import AccessController, SlidingWindowRateLimiter
    from .stt_service import BaseSTTProvider, create_stt_provider
except ImportError:
    from auth_tokens import create_web_token
    from config import AppConfig, get_config, resolve_webapp_url
    from database import NoteRepository, SchemaMismatchError, create_repository
    from llm_service import DEFAULT_MODE, PROMPT_MODES, BaseLLMProvider, create_llm_provider
    from rag_service import LocalVectorIndex, create_rag_index
    from rate_limiter import AccessController, SlidingWindowRateLimiter
    from stt_service import BaseSTTProvider, create_stt_provider


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@dataclass
class AppServices:
    """Container holding initialized application dependencies."""

    config: AppConfig
    repo: NoteRepository
    stt: BaseSTTProvider
    llm: BaseLLMProvider
    rag: LocalVectorIndex
    access: AccessController
    rate_limiter: SlidingWindowRateLimiter
    ai_semaphore: asyncio.Semaphore


def build_services(config: AppConfig | None = None) -> AppServices:
    """Initialize services from configuration."""
    cfg = config or get_config(require_bot_token=True)
    repo = create_repository(cfg)
    try:
        repo.ensure_schema()
    except SchemaMismatchError as exc:
        # Бот продолжает работать (команды /start, /link, /ask), но запись новых
        # заметок будет возвращать пользователю инструкцию по миграции.
        logger.error("Схема Supabase не готова: %s", exc)
    return AppServices(
        config=cfg,
        repo=repo,
        stt=create_stt_provider(cfg),
        llm=create_llm_provider(cfg),
        rag=create_rag_index(cfg),
        access=AccessController(cfg.allowed_user_ids),
        rate_limiter=SlidingWindowRateLimiter(
            cfg.rate_limit_max_requests, cfg.rate_limit_window_sec
        ),
        ai_semaphore=asyncio.Semaphore(1),
    )


def _extract_media_info(message: types.Message) -> tuple[str, str, int] | None:
    """Extract (file_id, extension, duration_sec) for voice, audio, or video_note."""
    if message.voice:
        return message.voice.file_id, ".ogg", int(message.voice.duration or 0)
    if message.audio:
        ext = os.path.splitext(message.audio.file_name or "")[1] or ".mp3"
        return message.audio.file_id, ext, int(message.audio.duration or 0)
    if message.video_note:
        return message.video_note.file_id, ".mp4", int(message.video_note.duration or 0)
    return None


def _build_note_keyboard(note_id: str, is_favorite: bool = False) -> InlineKeyboardMarkup:
    fav_label = "🌟 В избранном" if is_favorite else "⭐ В избранное"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=fav_label, callback_data=f"fav:{note_id}"),
                InlineKeyboardButton(text="📄 Полный текст", callback_data=f"full:{note_id}"),
            ],
            [
                InlineKeyboardButton(text="🔁 Переосмыслить", callback_data=f"redo:{note_id}"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del:{note_id}"),
            ],
        ]
    )


def _build_mode_keyboard(current_mode: str) -> InlineKeyboardMarkup:
    rows = []
    for mode_key, meta in PROMPT_MODES.items():
        prefix = "✓ " if mode_key == current_mode else ""
        rows.append(
            [InlineKeyboardButton(text=f"{prefix}{meta['label']}", callback_data=f"mode:{mode_key}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_note_html(
    *,
    title: str,
    summary: str,
    tags: list[str],
    mode: str,
    web_link: str,
) -> str:
    mode_label = PROMPT_MODES.get(mode, PROMPT_MODES[DEFAULT_MODE])["label"]
    tags_line = " ".join(f"#{html.escape(t)}" for t in tags) if tags else "#без_тегов"
    if _is_public_web_url(web_link):
        link_line = f'🔗 <a href="{html.escape(web_link, quote=True)}">Открыть в веб-интерфейсе</a>'
    else:
        link_line = "🔗 Для входа в веб-интерфейс отправьте /link"
    return (
        f"✅ <b>Заметка сохранена</b> ({html.escape(mode_label)})\n\n"
        f"📌 <b>{html.escape(title)}</b>\n"
        f"📝 {html.escape(summary)}\n\n"
        f"🏷 {tags_line}\n"
        f"{link_line}"
    )


def _is_public_web_url(url: str) -> bool:
    """Return True when URL can be used in Telegram inline buttons.

    Telegram отклоняет `http://localhost/...`, LAN-адреса и private IP
    ("Wrong HTTP URL"), поэтому для локального запуска ссылку/токен
    отправляем обычным текстом.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Доменное имя считаем публичным, если это не служебный хост.
        return "." in host and not host.endswith(".internal")
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
    )


def _make_web_token(cfg: AppConfig, user_id: int) -> str:
    return create_web_token(user_id, cfg.webapp_token_secret, cfg.webapp_token_ttl_sec)


def _live_webapp_url(cfg: AppConfig) -> str:
    """Актуальный публичный адрес (файл .webapp_url читается при каждом вызове)."""
    return resolve_webapp_url().rstrip("/") or cfg.webapp_url.rstrip("/")


def _make_web_link(cfg: AppConfig, user_id: int, base_url: str | None = None) -> str:
    token = _make_web_token(cfg, user_id)
    base = (base_url or _live_webapp_url(cfg)).rstrip("/")
    return f"{base}/?token={token}"


def _web_login_keyboard(cfg: AppConfig, user_id: int) -> InlineKeyboardMarkup | None:
    """Build an inline button only when the URL is accepted by Telegram."""
    link = _make_web_link(cfg, user_id)
    if not _is_public_web_url(link):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🌐 Открыть веб-интерфейс", url=link)]]
    )


def _format_web_link_error() -> str:
    return (
        "❌ Не удалось сформировать ссылку на веб-интерфейс.\n"
        "Проверьте, что секрет <code>WEBAPP_TOKEN_SECRET</code> задан, а "
        "<code>WEBAPP_URL</code> указывает на запущенный Streamlit "
        "(по умолчанию http://localhost:8501)."
    )


_SINGLE_INSTANCE_LOCK = None


def _acquire_single_instance_lock(bot_token: str):
    """Не даёт запустить два поллинг-экземпляра одного бота.

    Два процесса с одним токеном вызывают `TelegramConflictError`: Telegram
    отдаёт апдейты случайному экземпляру, поэтому `/link` может прийти со
    старым (уже мёртвым) адресом туннеля.
    """
    global _SINGLE_INSTANCE_LOCK
    if fcntl is None:
        return None
    digest = hashlib.sha256(bot_token.encode("utf-8")).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"smart_voice_notes_bot_{digest}.lock"
    handle = lock_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        logger.error(
            "Уже запущен другой экземпляр бота с этим токеном. "
            "Остановите его (pkill -f 'python bot.py'), иначе Telegram "
            "будет отдавать апдейты случайному процессу."
        )
        raise SystemExit(3) from None
    handle.write(str(os.getpid()))
    handle.flush()
    _SINGLE_INSTANCE_LOCK = handle
    return handle


async def _public_url_alive(url: str) -> bool:
    """Быстрая проверка, что публичный адрес веб-интерфейса отвечает."""
    try:
        timeout = aiohttp.ClientTimeout(total=4)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{url.rstrip('/')}/_stcore/health") as resp:
                return resp.status == 200
    except Exception:
        return False


async def _check_access_and_limit(
    services: AppServices,
    user_id: int,
    reply_target: types.Message,
) -> bool:
    if not services.access.is_allowed(user_id):
        logger.warning("Отклонен доступ для неразрешенного user_id=%s", user_id)
        await reply_target.answer("⛔ Это приватный бот. Доступ ограничен.")
        return False
    allowed, retry_after = services.rate_limiter.check_and_consume(user_id)
    if not allowed:
        await reply_target.answer(
            f"⏳ Слишком много запросов. Подождите примерно {retry_after} сек."
        )
        return False
    return True


def _split_long_html_chunks(text: str, limit: int = 3800) -> list[str]:
    """Split plain text into chunks that stay valid HTML after escaping."""
    if len(html.escape(text)) <= limit:
        return [html.escape(text)]
    raw_limit = max(1, limit // 2)
    return [html.escape(text[i : i + raw_limit]) for i in range(0, len(text), raw_limit)]


def register_handlers(dp: Dispatcher, services: AppServices) -> None:
    """Register all aiogram message and callback handlers."""

    @dp.message(Command("start", "help"))
    async def cmd_start(message: types.Message) -> None:
        if not message.from_user:
            return
        if not services.access.is_allowed(message.from_user.id):
            await message.answer("⛔ Это приватный бот. Доступ ограничен.")
            return
        reply_markup = None
        try:
            reply_markup = _web_login_keyboard(services.config, message.from_user.id)
        except Exception:
            logger.exception("Не удалось собрать ссылку на веб-интерфейс")

        text = (
            "🎙 <b>Smart Voice Notes готовы!</b>\n\n"
            "Отправьте голосовое сообщение, аудиофайл или видеокружочек — "
            "я расшифрую речь, структурирую её и сохраню в зашифрованном виде.\n\n"
            "<b>Команды:</b>\n"
            "/mode — выбрать режим обработки (заметка, задачи, конспект, пост)\n"
            "/ask &lt;вопрос&gt; — поиск ответа по вашим заметкам\n"
            "/link — получить защищенную ссылку на веб-интерфейс"
        )
        if reply_markup is None:
            text += (
                "\n\n<i>Веб-интерфейс запущен локально — /link пришлёт токен "
                "для входа в боковой панели Streamlit.</i>"
            )
        else:
            text += (
                "\n\n<i>Если кнопка не открывается, отправьте /link — пришлю "
                "адрес и токен для входа вручную.</i>"
            )
        try:
            await message.answer(text, reply_markup=reply_markup)
        except TelegramBadRequest:
            logger.warning("Telegram отклонил разметку стартового сообщения, отправляю без кнопки")
            await message.answer(text, reply_markup=None)

    @dp.message(Command("link"))
    async def cmd_link(message: types.Message) -> None:
        if not message.from_user:
            return
        if not await _check_access_and_limit(services, message.from_user.id, message):
            return
        try:
            base_url = _live_webapp_url(services.config)
            token = _make_web_token(services.config, message.from_user.id)
            link = f"{base_url}/?token={token}"
        except Exception:
            logger.exception("Ошибка генерации web-токена для user_id=%s", message.from_user.id)
            await message.answer(_format_web_link_error())
            return

        ttl_hours = max(1, services.config.webapp_token_ttl_sec // 3600)
        token_block = (
            "🔑 <b>Токен для ручного входа</b>\n"
            f"<code>{html.escape(token)}</code>\n"
            "<i>Вставьте его в боковой панели Streamlit в поле "
            "«Токен из ссылки /link».</i>"
        )

        if _is_public_web_url(link):
            alive = await _public_url_alive(base_url)
            text = (
                "🔗 <b>Вход в веб-интерфейс</b>\n\n"
                f'🌐 <a href="{html.escape(link, quote=True)}">'
                f"{html.escape(base_url)}</a>\n\n"
                f"{token_block}\n\n"
                f"<i>Ссылка и токен действуют {ttl_hours} ч. "
                "Если кнопка не открывается, откройте адрес и вставьте токен "
                "в боковой панели.</i>"
            )
            if not alive:
                text += (
                    "\n\n⚠️ <b>Публичный адрес сейчас не отвечает.</b> "
                    "Проверьте туннель: <code>./tunnel.sh</code> — бот подхватит "
                    "новый адрес автоматически."
                )
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🌐 Открыть веб-интерфейс", url=link)]]
            )
            try:
                await message.answer(text, reply_markup=keyboard)
                return
            except TelegramBadRequest:
                logger.warning("Telegram отклонил URL-кнопку, отправляю текст без кнопки")
            await message.answer(text)
            return

        # Локальный запуск: Telegram не принимает localhost/private IP в кнопках.
        await message.answer(
            "🔗 <b>Вход в веб-интерфейс</b>\n\n"
            f"🌐 Откройте на этом компьютере: <code>{html.escape(base_url)}</code>\n\n"
            f"{token_block}\n\n"
            f"<i>Токен действует {ttl_hours} ч. Чтобы кнопка-ссылка работала прямо "
            "из Telegram, запустите <code>./tunnel.sh</code> — бот подхватит "
            "публичный адрес автоматически.</i>"
        )

    @dp.message(Command("mode"))
    async def cmd_mode(message: types.Message) -> None:
        if not message.from_user:
            return
        if not await _check_access_and_limit(services, message.from_user.id, message):
            return
        current_mode = await asyncio.to_thread(services.repo.get_user_mode, message.from_user.id)
        await message.answer(
            "⚙️ <b>Выберите режим обработки голосовых сообщений:</b>",
            reply_markup=_build_mode_keyboard(current_mode),
        )

    @dp.callback_query(F.data.startswith("mode:"))
    async def cb_set_mode(callback: types.CallbackQuery) -> None:
        if not callback.from_user or not callback.data:
            return
        if not services.access.is_allowed(callback.from_user.id):
            await callback.answer("⛔ Нет доступа", show_alert=True)
            return
        mode = callback.data.split(":", 1)[1]
        if mode not in PROMPT_MODES:
            await callback.answer("Неизвестный режим", show_alert=True)
            return
        await asyncio.to_thread(services.repo.set_user_mode, callback.from_user.id, mode)
        if isinstance(callback.message, types.Message):
            await callback.message.edit_reply_markup(reply_markup=_build_mode_keyboard(mode))
        await callback.answer(f"Режим: {PROMPT_MODES[mode]['label']}")

    async def _answer_user_question(message: types.Message, query_text: str) -> None:
        if not message.from_user:
            return
        user_id = message.from_user.id
        if not await _check_access_and_limit(services, user_id, message):
            return
        status = await message.answer("🔍 Ищу ответ в ваших заметках...")
        try:
            notes = await asyncio.to_thread(services.repo.fetch_notes, user_id, limit=200)
            if not notes:
                await status.edit_text("📭 У вас пока нет сохраненных заметок.")
                return
            relevant = await asyncio.to_thread(
                services.rag.sync_and_search, user_id, query_text, notes, top_k=3
            )
            async with services.ai_semaphore:
                answer = await asyncio.to_thread(
                    services.llm.answer_question, query_text, relevant
                )
            for idx, chunk in enumerate(_split_long_html_chunks(answer)):
                if idx == 0:
                    await status.edit_text(chunk)
                else:
                    await message.answer(chunk)
        except Exception:
            logger.exception("Ошибка при ответе на вопрос user_id=%s", user_id)
            await status.edit_text("❌ Не удалось сформировать ответ по заметкам. Попробуйте позже.")

    @dp.message(Command("ask"))
    async def cmd_ask(message: types.Message) -> None:
        query_text = (message.text or "").partition(" ")[2].strip()
        if not query_text:
            await message.answer("Использование: <code>/ask что я планировал на выходные?</code>")
            return
        await _answer_user_question(message, query_text)

    @dp.message(F.voice | F.audio | F.video_note)
    async def handle_media(message: types.Message, bot: Bot) -> None:
        if not message.from_user:
            return
        user_id = message.from_user.id
        if not await _check_access_and_limit(services, user_id, message):
            return

        try:
            await asyncio.to_thread(services.repo.ensure_schema)
        except SchemaMismatchError as exc:
            logger.error("Отказ в обработке медиа: %s", exc)
            await message.answer(
                "❌ База данных Supabase не обновлена до зашифрованной схемы.\n"
                "Выполните <code>voice_bot/migrations/001_encrypted_notes_schema.sql</code> "
                "в SQL Editor проекта Supabase и перезапустите бота."
            )
            return

        media = _extract_media_info(message)
        if not media:
            return
        file_id, ext, duration_sec = media
        if duration_sec > services.config.max_audio_duration_sec:
            await message.answer(
                f"⚠️ Запись слишком длинная ({duration_sec} сек). "
                f"Максимум: {services.config.max_audio_duration_sec} сек."
            )
            return

        status = await message.answer("📡 Скачиваю аудио...")
        local_path = os.path.join(services.config.temp_dir, f"{user_id}_{file_id}{ext}")

        try:
            tg_file = await bot.get_file(file_id)
            if not tg_file.file_path:
                await status.edit_text("❌ Telegram не вернул путь к файлу.")
                return
            await bot.download_file(tg_file.file_path, destination=local_path)

            if services.ai_semaphore.locked():
                await status.edit_text("⏳ Ожидаю своей очереди на обработку...")

            async with services.ai_semaphore:
                await status.edit_text("🔊 Распознаю речь (Whisper)...")
                transcript = await asyncio.to_thread(services.stt.transcribe, local_path)
                if not transcript.text:
                    await status.edit_text("❌ Не удалось распознать речь в сообщении.")
                    return

                mode = await asyncio.to_thread(services.repo.get_user_mode, user_id)
                recent_notes = await asyncio.to_thread(
                    services.repo.fetch_notes, user_id, limit=2
                )
                context = "\n".join(n.get("summary", "") for n in recent_notes if n.get("summary"))

                await status.edit_text(f"🧠 Анализирую ({services.config.llm_model})...")
                analysis = await asyncio.to_thread(
                    services.llm.analyze_text,
                    transcript.text,
                    mode=mode,
                    context=context,
                    max_chars_per_chunk=services.config.max_chars_per_chunk,
                )

            await status.edit_text("🔐 Шифрую (AES-256) и сохраняю в облако...")
            storage_path = await asyncio.to_thread(
                services.repo.upload_encrypted_audio, local_path, user_id
            )
            saved_note = await asyncio.to_thread(
                services.repo.save_note,
                user_id=user_id,
                title=analysis.title,
                raw_text=transcript.text,
                cleaned_text=analysis.text,
                summary=analysis.summary,
                tags=analysis.tags,
                storage_path=storage_path,
                duration_sec=transcript.duration_sec or duration_sec,
                mode=mode,
            )

            note_id = str(saved_note.get("id") or "")
            if note_id:
                searchable = f"{analysis.title} {analysis.summary} {analysis.text} {' '.join(analysis.tags)}"
                await asyncio.to_thread(services.rag.index_note, user_id, note_id, searchable)

            web_link = _make_web_link(services.config, user_id)
            keyboard = _build_note_keyboard(note_id) if note_id else None
            await status.edit_text(
                _format_note_html(
                    title=analysis.title,
                    summary=analysis.summary,
                    tags=analysis.tags,
                    mode=mode,
                    web_link=web_link,
                ),
                reply_markup=keyboard,
            )
        except SchemaMismatchError as exc:
            logger.error("Схема Supabase устарела: %s", exc)
            await status.edit_text(
                "❌ База данных Supabase не обновлена до зашифрованной схемы.\n"
                "Выполните <code>voice_bot/migrations/001_encrypted_notes_schema.sql</code> "
                "в SQL Editor проекта Supabase и перезапустите бота."
            )
        except Exception:
            logger.exception("Ошибка обработки медиафайла для user_id=%s", user_id)
            await status.edit_text("❌ Произошла ошибка при обработке сообщения. Попробуйте позже.")
        finally:
            if os.path.exists(local_path):
                os.remove(local_path)

    @dp.callback_query(F.data.regexp(r"^(fav|full|redo|del):"))
    async def handle_note_action(callback: types.CallbackQuery) -> None:
        if not callback.from_user or not callback.data:
            return
        user_id = callback.from_user.id
        if not services.access.is_allowed(user_id):
            await callback.answer("⛔ Нет доступа", show_alert=True)
            return

        action, note_id = callback.data.split(":", 1)
        if action == "fav":
            new_state = await asyncio.to_thread(services.repo.toggle_favorite, note_id, user_id)
            if new_state is None:
                await callback.answer("Заметка не найдена", show_alert=True)
                return
            if isinstance(callback.message, types.Message):
                await callback.message.edit_reply_markup(
                    reply_markup=_build_note_keyboard(note_id, is_favorite=new_state)
                )
            await callback.answer("Добавлено в избранное ⭐" if new_state else "Убрано из избранного")
            return

        if action == "full":
            note = await asyncio.to_thread(services.repo.get_note, note_id, user_id)
            if not note:
                await callback.answer("Заметка не найдена", show_alert=True)
                return
            await callback.answer()
            if isinstance(callback.message, types.Message):
                header = f"📄 <b>{html.escape(note['title'])}</b>\n\n"
                for idx, chunk in enumerate(_split_long_html_chunks(note["cleaned_text"])):
                    await callback.message.answer((header if idx == 0 else "") + chunk)
            return

        if action == "redo":
            allowed, retry_after = services.rate_limiter.check_and_consume(user_id)
            if not allowed:
                await callback.answer(
                    f"⏳ Слишком много запросов. Подождите примерно {retry_after} сек.",
                    show_alert=True,
                )
                return
            note = await asyncio.to_thread(services.repo.get_note, note_id, user_id)
            if not note:
                await callback.answer("Заметка не найдена", show_alert=True)
                return
            await callback.answer("Переосмысляю заметку...")
            mode = await asyncio.to_thread(services.repo.get_user_mode, user_id)
            async with services.ai_semaphore:
                analysis = await asyncio.to_thread(
                    services.llm.analyze_text,
                    note["raw_text"],
                    mode=mode,
                    max_chars_per_chunk=services.config.max_chars_per_chunk,
                )
            updated = await asyncio.to_thread(
                services.repo.update_note,
                note_id,
                user_id,
                title=analysis.title,
                cleaned_text=analysis.text,
                summary=analysis.summary,
                tags=analysis.tags,
                mode=mode,
            )
            if updated:
                searchable = f"{analysis.title} {analysis.summary} {analysis.text} {' '.join(analysis.tags)}"
                await asyncio.to_thread(services.rag.index_note, user_id, note_id, searchable)
            if isinstance(callback.message, types.Message):
                web_link = _make_web_link(services.config, user_id)
                await callback.message.edit_text(
                    _format_note_html(
                        title=analysis.title,
                        summary=analysis.summary,
                        tags=analysis.tags,
                        mode=mode,
                        web_link=web_link,
                    ),
                    reply_markup=_build_note_keyboard(
                        note_id, is_favorite=bool(updated and updated.get("is_favorite"))
                    ),
                )
            return

        if action == "del":
            deleted = await asyncio.to_thread(services.repo.delete_note, note_id, user_id)
            if not deleted:
                await callback.answer("Заметка уже удалена", show_alert=True)
                return
            await asyncio.to_thread(services.rag.remove_note, user_id, note_id)
            if isinstance(callback.message, types.Message):
                await callback.message.edit_text("🗑 Заметка и аудиофайл удалены.")
            await callback.answer("Удалено")

    @dp.message(F.text & ~F.text.startswith("/"))
    async def handle_plain_text(message: types.Message) -> None:
        if not message.text:
            return
        await _answer_user_question(message, message.text.strip())

    @dp.errors()
    async def handle_error(event: types.ErrorEvent) -> bool:
        logger.exception("Необработанная ошибка в обработчике: %s", event.exception)
        return True


async def main() -> None:
    """Bot entrypoint."""
    cfg = get_config(require_bot_token=True)
    _acquire_single_instance_lock(cfg.bot_token)
    try:
        services = build_services(cfg)
    except SchemaMismatchError as exc:
        logger.critical("Запуск остановлен: %s", exc)
        raise SystemExit(2) from exc
    bot = Bot(
        token=services.config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    register_handlers(dp, services)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Справка и запуск"),
            BotCommand(command="mode", description="Режим обработки (заметка/задачи/конспект)"),
            BotCommand(command="ask", description="Задать вопрос по своим заметкам"),
            BotCommand(command="link", description="Ссылка и токен для входа в веб"),
        ]
    )
    logger.info("Smart Voice Notes Bot запущен (модель LLM=%s, STT=%s)", services.config.llm_model, services.config.whisper_model)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
