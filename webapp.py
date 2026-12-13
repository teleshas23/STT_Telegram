"""Streamlit Web Dashboard for encrypted Smart Voice Notes."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import streamlit as st

try:
    from .auth_tokens import verify_web_token
    from .config import get_config
    from .database import SchemaMismatchError, create_repository
    from .llm_service import PROMPT_MODES, normalize_tags
    from .rag_service import create_rag_index
except ImportError:
    from auth_tokens import verify_web_token
    from config import get_config
    from database import SchemaMismatchError, create_repository
    from llm_service import PROMPT_MODES, normalize_tags
    from rag_service import create_rag_index


st.set_page_config(page_title="Smart Voice Notes", page_icon="🎙", layout="wide")


@st.cache_resource
def _get_app_dependencies():
    cfg = get_config(require_bot_token=False)
    repo = create_repository(cfg)
    repo.ensure_schema()
    rag = create_rag_index(cfg)
    return cfg, repo, rag


def _guess_audio_mime(data: bytes) -> str:
    """Detect playable MIME type of decrypted audio/video bytes (no container metadata)."""
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:4] == b"RIFF":
        return "audio/wav"
    if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xfa"):
        return "audio/mpeg"
    if data[4:8] == b"ftyp":
        return "video/mp4"
    return "audio/ogg"


def _notes_to_markdown(notes: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for n in notes:
        tags_str = ", ".join(n.get("tags") or [])
        created = str(n.get("created_at") or "")[:19].replace("T", " ")
        blocks.append(
            f"# {n.get('title', 'Без названия')}\n\n"
            f"- **Дата:** {created}\n"
            f"- **Теги:** {tags_str}\n"
            f"- **Избранное:** {'Да' if n.get('is_favorite') else 'Нет'}\n\n"
            f"## Краткая суть\n{n.get('summary', '')}\n\n"
            f"## Текст заметки\n{n.get('cleaned_text', '')}\n"
        )
    return "\n---\n\n".join(blocks)


def _authenticate_session(cfg) -> int | None:
    if "token" in st.query_params:
        token = str(st.query_params["token"])
        verified_uid = verify_web_token(token, cfg.webapp_token_secret)
        if verified_uid is not None:
            st.session_state.u_id = verified_uid
            # Токен намеренно остаётся в query-параметрах: Streamlit создаёт новую
            # сессию при перезагрузке страницы, и без токена пришлось бы входить
            # заново. Кнопка «Выйти» очищает query-параметры.
        else:
            st.error("🔒 Ссылка недействительна или срок её действия истек. Запросите новую через /link в боте.")

    if "u_id" in st.session_state:
        return int(st.session_state.u_id)

    if cfg.allow_insecure_dev_login:
        st.sidebar.warning("⚠️ Включен dev-режим входа по ID (ALLOW_INSECURE_DEV_LOGIN=1).")
        uid_input = st.sidebar.number_input("Telegram User ID (dev)", min_value=0, step=1, value=0)
        if uid_input > 0:
            st.session_state.u_id = int(uid_input)
            st.rerun()

    # Ручной вход по токену — на случай, если ссылка из бота не открывается
    # автоматически (например, скопирована из чата на другом устройстве).
    manual_token = st.sidebar.text_input(
        "Токен из ссылки /link",
        type="password",
        placeholder="вставьте token=... или ссылку целиком",
        key="manual_token_input",
    )
    if manual_token.strip():
        candidate = manual_token.strip()
        if "token=" in candidate:
            candidate = candidate.split("token=", 1)[1].split("&", 1)[0]
        verified_uid = verify_web_token(candidate, cfg.webapp_token_secret)
        if verified_uid is not None:
            st.session_state.u_id = verified_uid
            st.query_params["token"] = candidate
            st.rerun()
        else:
            st.sidebar.error("Токен недействителен или истёк. Запросите новый через /link.")

    return None


def _filter_notes(
    notes: list[dict[str, Any]],
    *,
    search_query: str,
    selected_tags: list[str],
    favorites_only: bool,
    date_from: date | None,
    date_to: date | None,
) -> list[dict[str, Any]]:
    q = search_query.strip().lower()
    result: list[dict[str, Any]] = []
    for note in notes:
        if favorites_only and not note.get("is_favorite"):
            continue
        note_tags = note.get("tags") or []
        if selected_tags and not any(t in note_tags for t in selected_tags):
            continue
        created_date_str = str(note.get("created_at") or "")[:10]
        if date_from and created_date_str and created_date_str < date_from.isoformat():
            continue
        if date_to and created_date_str and created_date_str > date_to.isoformat():
            continue
        if q:
            haystack = " ".join(
                [
                    str(note.get("title") or ""),
                    str(note.get("summary") or ""),
                    str(note.get("cleaned_text") or ""),
                    str(note.get("raw_text") or ""),
                    " ".join(note_tags),
                ]
            ).lower()
            if q not in haystack:
                continue
        result.append(note)
    return result


def main() -> None:
    try:
        cfg, repo, rag = _get_app_dependencies()
    except SchemaMismatchError as exc:
        st.error("🗄 База данных Supabase не обновлена до зашифрованной схемы.")
        st.code(str(exc), language="text")
        st.info(
            "Откройте SQL Editor проекта Supabase и выполните файл "
            "`voice_bot/migrations/001_encrypted_notes_schema.sql` "
            "(для чистой БД — `voice_bot/schema.sql`), затем перезапустите приложение."
        )
        return
    except Exception as exc:
        st.error(f"Ошибка инициализации конфигурации: {exc}")
        st.info("Проверьте секреты в keyring командой `python setup_secrets.py --check`.")
        return

    u_id = _authenticate_session(cfg)
    if u_id is None:
        st.title("🎙 Smart Voice Notes")
        st.info(
            "👋 Для безопасного доступа к зашифрованным заметкам перейдите по персональной "
            "подписанной ссылке из Telegram-бота (команда `/link`)."
        )
        return

    st.title(f"🗒 Мои заметки (ID: {u_id})")

    if st.sidebar.button("🚪 Выйти"):
        st.session_state.pop("u_id", None)
        st.session_state.pop("audio_cache", None)
        # Иначе сохранённый в поле токен сразу авторизует сессию снова.
        st.session_state.pop("manual_token_input", None)
        st.query_params.clear()
        st.rerun()

    with st.expander("➕ Создать текстовую заметку вручную"):
        with st.form("create_manual_note", clear_on_submit=True):
            m_title = st.text_input("Заголовок")
            m_text = st.text_area("Текст заметки", height=120)
            m_tags = st.text_input("Теги (через запятую)")
            submitted = st.form_submit_button("💾 Сохранить заметку")
            if submitted:
                if not m_text.strip():
                    st.warning("Введите текст заметки.")
                else:
                    clean_tags = normalize_tags(m_tags)
                    summary = m_text.strip()[:180]
                    created = repo.save_note(
                        user_id=u_id,
                        title=m_title.strip() or "Текстовая заметка",
                        raw_text=m_text.strip(),
                        cleaned_text=m_text.strip(),
                        summary=summary,
                        tags=clean_tags,
                        storage_path="",
                        duration_sec=0,
                        mode="note",
                    )
                    if created.get("id"):
                        rag.index_note(
                            u_id,
                            str(created["id"]),
                            f"{created['title']} {created['cleaned_text']} {' '.join(clean_tags)}",
                        )
                    st.success("Заметка зашифрована и сохранена.")
                    st.rerun()

    try:
        notes = repo.fetch_notes(u_id)
    except Exception as exc:
        st.error(f"Ошибка загрузки заметок: {exc}")
        return

    if not notes:
        st.info("Заметок пока нет. Отправьте голосовое сообщение боту или создайте заметку выше.")
        return

    # Sidebar filters & export
    st.sidebar.header("🔎 Поиск и фильтры")
    search_query = st.sidebar.text_input("Поиск по тексту", placeholder="Ключевые слова...")
    all_tags = sorted({t for n in notes for t in (n.get("tags") or [])})
    selected_tags = st.sidebar.multiselect("Фильтр по тегам", all_tags)
    favorites_only = st.sidebar.checkbox("⭐ Только избранное")
    use_date_filter = st.sidebar.checkbox("📅 Фильтр по дате")
    note_dates = []
    for n in notes:
        created_raw = str(n.get("created_at") or "")[:10]
        try:
            note_dates.append(date.fromisoformat(created_raw))
        except ValueError:
            continue
    min_note_date = min(note_dates) if note_dates else date.today()
    date_from = st.sidebar.date_input("От", value=min_note_date) if use_date_filter else None
    date_to = st.sidebar.date_input("До", value=date.today()) if use_date_filter else None

    filtered = _filter_notes(
        notes,
        search_query=search_query,
        selected_tags=selected_tags,
        favorites_only=favorites_only,
        date_from=date_from,
        date_to=date_to,
    )

    st.sidebar.divider()
    st.sidebar.caption(f"Показано: {len(filtered)} из {len(notes)}")
    st.sidebar.download_button(
        "⬇️ Экспорт в Markdown",
        data=_notes_to_markdown(filtered),
        file_name="voice_notes.md",
        mime="text/markdown",
    )
    st.sidebar.download_button(
        "⬇️ Экспорт в JSON",
        data=json.dumps(filtered, ensure_ascii=False, indent=2),
        file_name="voice_notes.json",
        mime="application/json",
    )

    audio_cache: dict[str, bytes] = st.session_state.setdefault("audio_cache", {})

    for n in filtered:
        note_id = str(n["id"])
        created_str = str(n.get("created_at") or "")
        date_part = created_str[:10] if len(created_str) >= 10 else ""
        time_part = created_str[11:16] if len(created_str) >= 16 else ""
        star = "⭐ " if n.get("is_favorite") else ""
        mode_label = PROMPT_MODES.get(n.get("mode", "note"), {}).get("label", "📝")
        header = f"{star}📌 {n['title']} — {time_part} ({date_part}) · {mode_label}"

        with st.expander(header):
            col_meta, col_fav, col_del = st.columns([6, 1, 1])
            with col_meta:
                st.write(f"**Суть:** {n['summary']}")
            with col_fav:
                fav_btn = "🌟" if n.get("is_favorite") else "☆"
                if st.button(fav_btn, key=f"fav_{note_id}", help="Избранное"):
                    repo.toggle_favorite(note_id, u_id)
                    st.rerun()
            with col_del:
                if st.button("🗑", key=f"del_{note_id}", help="Удалить заметку и аудио"):
                    repo.delete_note(note_id, u_id)
                    rag.remove_note(u_id, note_id)
                    audio_cache.pop(note_id, None)
                    st.rerun()

            if n.get("storage_path"):
                if note_id in audio_cache:
                    st.audio(audio_cache[note_id], format=_guess_audio_mime(audio_cache[note_id]))
                elif st.button("🔊 Расшифровать и прослушать аудио", key=f"play_{note_id}"):
                    try:
                        audio_cache[note_id] = repo.download_decrypted_audio(
                            n["storage_path"], u_id
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Не удалось расшифровать аудио: {exc}")

            with st.form(f"edit_form_{note_id}"):
                edit_title = st.text_input("Заголовок", value=n["title"])
                edit_text = st.text_area("Обработанный текст", value=n["cleaned_text"], height=160)
                edit_tags = st.text_input("Теги (через запятую)", value=", ".join(n.get("tags") or []))
                if st.form_submit_button("💾 Сохранить изменения"):
                    cleaned_tags = normalize_tags(edit_tags)
                    repo.update_note(
                        note_id,
                        u_id,
                        title=edit_title.strip() or n["title"],
                        cleaned_text=edit_text.strip(),
                        tags=cleaned_tags,
                    )
                    rag.index_note(
                        u_id,
                        note_id,
                        f"{edit_title} {n['summary']} {edit_text} {' '.join(cleaned_tags)}",
                    )
                    st.success("Изменения сохранены и зашифрованы.")
                    st.rerun()

            if n.get("raw_text") and n["raw_text"] != n["cleaned_text"]:
                with st.popover("Исходная расшифровка Whisper"):
                    st.text(n["raw_text"])

            tags_caption = ", ".join(f"#{t}" for t in (n.get("tags") or [])) or "без тегов"
            st.caption(f"🏷 {tags_caption} | ⏱ {n.get('duration_sec', 0)} сек.")


if __name__ == "__main__":
    main()
