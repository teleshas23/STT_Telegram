"""Диагностика окружения Smart Voice Notes.

Запуск:
    python doctor.py

Проверяет секреты, схему Supabase, доступ к Storage, наличие ffmpeg,
Ollama и моделей, а также запись в локальные каталоги.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

try:
    from .config import load_config
    from .database import SchemaMismatchError, create_repository
except ImportError:
    from config import load_config
    from database import SchemaMismatchError, create_repository


def _ok(message: str) -> None:
    print(f"  [OK]   {message}")


def _fail(message: str) -> None:
    print(f"  [FAIL] {message}")


def _warn(message: str) -> None:
    print(f"  [WARN] {message}")


def _check_ffmpeg() -> bool:
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, timeout=10)
        _ok("ffmpeg доступен")
        return True
    except (OSError, subprocess.SubprocessError):
        _fail("ffmpeg не найден. Установите: sudo apt install ffmpeg")
        return False


def _check_dirs(cfg) -> bool:
    ok = True
    for path in (cfg.temp_dir, cfg.data_dir):
        try:
            os.makedirs(path, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path, delete=True):
                pass
            _ok(f"каталог доступен для записи: {path}")
        except OSError as exc:
            _fail(f"нет записи в каталог {path}: {exc}")
            ok = False
    return ok


def _check_ollama(cfg) -> bool:
    try:
        import ollama
    except ImportError:
        _fail("пакет 'ollama' не установлен")
        return False
    try:
        response = ollama.list()
        raw_models = (
            response.get("models", [])
            if isinstance(response, dict)
            else getattr(response, "models", [])
        )
        names: set[str] = set()
        for item in raw_models:
            if isinstance(item, dict):
                name = item.get("model") or item.get("name")
            else:
                name = getattr(item, "model", None) or getattr(item, "name", None)
            if name:
                names.add(str(name))
        if any(n.split(":")[0] == cfg.llm_model.split(":")[0] for n in names):
            _ok(f"модель LLM найдена: {cfg.llm_model}")
        else:
            _fail(f"модель LLM не найдена. Выполните: ollama pull {cfg.llm_model}")
            return False
        if cfg.ollama_embed_model:
            if any(n == cfg.ollama_embed_model or n.startswith(cfg.ollama_embed_model + ":") for n in names):
                _ok(f"модель эмбеддингов найдена: {cfg.ollama_embed_model}")
            else:
                _warn(
                    f"модель эмбеддингов {cfg.ollama_embed_model} не найдена — "
                    "RAG будет использовать офлайн-эмбеддер (ollama pull bge-m3 для лучшего качества)"
                )
        return True
    except Exception as exc:
        _fail(f"Ollama недоступна ({exc}). Запустите 'ollama serve'")
        return False


def _check_supabase(cfg) -> bool:
    repo = create_repository(cfg)
    ok = True
    try:
        repo.ensure_schema()
        _ok("схема Supabase актуальна (зашифрованные колонки на месте)")
    except SchemaMismatchError as exc:
        _fail(str(exc))
        ok = False
    except Exception as exc:
        _fail(f"нет доступа к Supabase ({exc})")
        return False

    try:
        repo.client.storage.from_(cfg.supabase_bucket).list()
        _ok(f"Storage bucket доступен: {cfg.supabase_bucket}")
    except Exception as exc:
        _fail(f"Storage bucket недоступен ({exc}). Проверьте имя bucket и права")
        ok = False
    return ok


def main() -> int:
    print("Smart Voice Notes: диагностика окружения\n")
    try:
        cfg = load_config(require_bot_token=False)
    except Exception as exc:
        _fail(f"не удалось загрузить секреты/конфигурацию: {exc}")
        print("\nПодсказка: выполните 'python setup_secrets.py' и 'python setup_secrets.py --check'.")
        return 1

    checks = [
        _check_ffmpeg(),
        _check_dirs(cfg),
        _check_ollama(cfg),
        _check_supabase(cfg),
    ]

    print()
    if all(checks):
        print("Все проверки пройдены. Можно запускать bot.py и streamlit run webapp.py.")
        return 0
    print("Есть проблемы — исправьте пункты [FAIL] выше и запустите doctor.py повторно.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
