"""Backup RAG SQLite index and cleanup old temp audio files."""

from __future__ import annotations

import glob
import os
import shutil
import time


def main() -> int:
    data_dir = os.getenv("DATA_DIR", "data")
    temp_dir = os.getenv("TEMP_DIR", "temp_audio")
    backup_dir = os.getenv("BACKUP_DIR", "backups")
    max_temp_age_sec = int(os.getenv("MAX_TEMP_AGE_SEC", "86400"))

    os.makedirs(backup_dir, exist_ok=True)

    index_path = os.path.join(data_dir, "rag_index.sqlite3")
    if os.path.exists(index_path):
        ts = time.strftime("%Y%m%d_%H%M%S")
        shutil.copy2(index_path, os.path.join(backup_dir, f"rag_index_{ts}.sqlite3"))
        print(f"backup: {index_path} -> {backup_dir}")
    else:
        print(f"backup: файл индекса не найден ({index_path}), пропуск")

    now = time.time()
    removed = 0
    for path in glob.glob(os.path.join(temp_dir, "*")):
        if os.path.isfile(path) and now - os.path.getmtime(path) > max_temp_age_sec:
            os.remove(path)
            removed += 1
    print(f"cleanup: удалено временных файлов: {removed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
