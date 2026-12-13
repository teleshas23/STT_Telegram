"""Supabase repository with client-side AES-256-GCM encryption for notes and audio."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from .config import AppConfig, get_config
    from .crypto_service import CryptoError, CryptoService
except ImportError:
    from config import AppConfig, get_config
    from crypto_service import CryptoError, CryptoService


logger = logging.getLogger(__name__)


REQUIRED_NOTE_COLUMNS = (
    "title_enc",
    "raw_text_enc",
    "cleaned_text_enc",
    "summary_enc",
    "tags_enc",
    "storage_path",
    "duration_sec",
    "mode",
    "is_favorite",
    "updated_at",
)


class SchemaMismatchError(RuntimeError):
    """Raised when the remote Supabase schema is outdated (plaintext schema)."""


class NoteRepository:
    """Encapsulates all encrypted note and audio operations against Supabase."""

    def __init__(
        self,
        client: Any,
        crypto: CryptoService,
        bucket_name: str = "voice-notes",
    ) -> None:
        self.client = client
        self.crypto = crypto
        self.bucket_name = bucket_name

    def ensure_schema(self) -> None:
        """Fail fast with an actionable error when Supabase schema is outdated.

        Старая (незашифрованная) схема таблицы `notes` не содержит *_enc-колонок,
        поэтому запись заметки падала с PGRST204. Здесь мы заранее проверяем
        наличие всех необходимых колонок.
        """
        try:
            (
                self.client.table("notes")
                .select(",".join(REQUIRED_NOTE_COLUMNS))
                .limit(0)
                .execute()
            )
        except Exception as exc:
            missing_hint = self._looks_like_legacy_schema()
            base = (
                "Схема таблицы 'notes' в Supabase устарела: отсутствуют зашифрованные "
                "колонки. Выполните voice_bot/migrations/001_encrypted_notes_schema.sql "
                "(или voice_bot/schema.sql для чистой установки) в SQL Editor проекта "
                "Supabase и перезапустите сервис."
            )
            if missing_hint:
                base += " Похоже, используется старая незашифрованная таблица."
            raise SchemaMismatchError(base) from exc

    def _looks_like_legacy_schema(self) -> bool:
        try:
            self.client.table("notes").select("title").limit(0).execute()
            return True
        except Exception:
            return False

    def upload_encrypted_audio(self, file_path: str, user_id: int) -> str:
        """Encrypt local audio file with AES-256-GCM and upload to private Supabase Storage."""
        raw_bytes = Path(file_path).read_bytes()
        encrypted_blob = self.crypto.encrypt_bytes(raw_bytes, user_id=user_id, field="audio")
        storage_path = f"{user_id}/{uuid.uuid4().hex}.enc"
        self.client.storage.from_(self.bucket_name).upload(
            storage_path,
            encrypted_blob,
            file_options={"content-type": "application/octet-stream"},
        )
        return storage_path

    def download_decrypted_audio(self, storage_path: str, user_id: int) -> bytes:
        """Download encrypted audio blob from Supabase Storage and decrypt in memory."""
        blob = self.client.storage.from_(self.bucket_name).download(storage_path)
        return self.crypto.decrypt_bytes(blob, user_id=user_id, field="audio")

    def save_note(
        self,
        *,
        user_id: int,
        title: str,
        raw_text: str,
        cleaned_text: str,
        summary: str,
        tags: list[str],
        storage_path: str,
        duration_sec: int = 0,
        mode: str = "note",
    ) -> dict[str, Any]:
        """Encrypt all sensitive fields and insert note record into Supabase."""
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "user_id": user_id,
            "title_enc": self.crypto.encrypt_text(title, user_id=user_id, field="title"),
            "raw_text_enc": self.crypto.encrypt_text(raw_text, user_id=user_id, field="raw_text"),
            "cleaned_text_enc": self.crypto.encrypt_text(
                cleaned_text, user_id=user_id, field="cleaned_text"
            ),
            "summary_enc": self.crypto.encrypt_text(summary, user_id=user_id, field="summary"),
            "tags_enc": self.crypto.encrypt_json(tags, user_id=user_id, field="tags"),
            "storage_path": storage_path,
            "duration_sec": max(0, int(duration_sec)),
            "mode": mode,
            "is_favorite": False,
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        response = self.client.table("notes").insert(payload).execute()
        rows = getattr(response, "data", None) or []
        if rows:
            return self._decrypt_row(rows[0], user_id)
        return {
            "id": None,
            "user_id": user_id,
            "title": title,
            "raw_text": raw_text,
            "cleaned_text": cleaned_text,
            "summary": summary,
            "tags": tags,
            "storage_path": storage_path,
            "duration_sec": duration_sec,
            "mode": mode,
            "is_favorite": False,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

    def _decrypt_row(self, row: dict[str, Any], user_id: int) -> dict[str, Any]:
        """Decrypt a single database row into a plain dictionary for UI/bot use."""
        row_user_id = int(row.get("user_id", user_id))
        if row_user_id != user_id:
            raise CryptoError("Несоответствие владельца заметки")

        tags_val = self.crypto.decrypt_json(row["tags_enc"], user_id=user_id, field="tags")
        if not isinstance(tags_val, list):
            tags_val = []

        return {
            "id": row["id"],
            "user_id": row_user_id,
            "title": self.crypto.decrypt_text(row["title_enc"], user_id=user_id, field="title"),
            "raw_text": self.crypto.decrypt_text(
                row["raw_text_enc"], user_id=user_id, field="raw_text"
            ),
            "cleaned_text": self.crypto.decrypt_text(
                row["cleaned_text_enc"], user_id=user_id, field="cleaned_text"
            ),
            "summary": self.crypto.decrypt_text(
                row["summary_enc"], user_id=user_id, field="summary"
            ),
            "tags": [str(t) for t in tags_val if str(t).strip()],
            "storage_path": row.get("storage_path", ""),
            "duration_sec": int(row.get("duration_sec") or 0),
            "mode": row.get("mode") or "note",
            "is_favorite": bool(row.get("is_favorite", False)),
            "created_at": row.get("created_at", ""),
            "updated_at": row.get("updated_at", row.get("created_at", "")),
        }

    def fetch_notes(self, user_id: int, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Fetch and decrypt notes for user_id ordered newest-first."""
        query = (
            self.client.table("notes")
            .select("*")
            .eq("user_id", user_id)
            .order("created_at", desc=True)
        )
        if limit is not None and limit > 0:
            query = query.limit(limit)
        response = query.execute()
        rows = getattr(response, "data", None) or []

        notes: list[dict[str, Any]] = []
        for row in rows:
            try:
                notes.append(self._decrypt_row(row, user_id))
            except (CryptoError, KeyError) as exc:
                logger.warning("Не удалось расшифровать заметку %s: %s", row.get("id"), exc)
        return notes

    def get_note(self, note_id: str, user_id: int) -> dict[str, Any] | None:
        """Fetch and decrypt a single note owned by user_id."""
        response = (
            self.client.table("notes")
            .select("*")
            .eq("id", note_id)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        rows = getattr(response, "data", None) or []
        if not rows:
            return None
        return self._decrypt_row(rows[0], user_id)

    def update_note(
        self,
        note_id: str,
        user_id: int,
        *,
        title: str | None = None,
        cleaned_text: str | None = None,
        summary: str | None = None,
        tags: list[str] | None = None,
        mode: str | None = None,
    ) -> dict[str, Any] | None:
        """Re-encrypt modified fields and persist changes for note owned by user_id."""
        updates: dict[str, Any] = {"updated_at": datetime.now(timezone.utc).isoformat()}
        if title is not None:
            updates["title_enc"] = self.crypto.encrypt_text(title, user_id=user_id, field="title")
        if cleaned_text is not None:
            updates["cleaned_text_enc"] = self.crypto.encrypt_text(
                cleaned_text, user_id=user_id, field="cleaned_text"
            )
        if summary is not None:
            updates["summary_enc"] = self.crypto.encrypt_text(
                summary, user_id=user_id, field="summary"
            )
        if tags is not None:
            updates["tags_enc"] = self.crypto.encrypt_json(tags, user_id=user_id, field="tags")
        if mode is not None:
            updates["mode"] = mode

        self.client.table("notes").update(updates).eq("id", note_id).eq("user_id", user_id).execute()
        return self.get_note(note_id, user_id)

    def set_favorite(self, note_id: str, user_id: int, is_favorite: bool) -> None:
        """Update favorite flag for a note owned by user_id."""
        updates = {
            "is_favorite": bool(is_favorite),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self.client.table("notes").update(updates).eq("id", note_id).eq("user_id", user_id).execute()

    def toggle_favorite(self, note_id: str, user_id: int) -> bool | None:
        """Flip favorite state and return the new boolean value, or None if not found."""
        note = self.get_note(note_id, user_id)
        if not note:
            return None
        new_value = not note["is_favorite"]
        self.set_favorite(note_id, user_id, new_value)
        return new_value

    def delete_note(self, note_id: str, user_id: int) -> bool:
        """Delete note row and its encrypted audio blob from Supabase Storage."""
        note = self.get_note(note_id, user_id)
        if not note:
            return False
        storage_path = note.get("storage_path")
        self.client.table("notes").delete().eq("id", note_id).eq("user_id", user_id).execute()
        if storage_path:
            try:
                self.client.storage.from_(self.bucket_name).remove([storage_path])
            except Exception as exc:
                logger.warning("Не удалось удалить аудиофайл %s из Storage: %s", storage_path, exc)
        return True

    def get_user_mode(self, user_id: int) -> str:
        """Fetch user's preferred processing mode (defaults to 'note')."""
        try:
            response = (
                self.client.table("user_settings")
                .select("mode")
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
            rows = getattr(response, "data", None) or []
            if rows and rows[0].get("mode"):
                return str(rows[0]["mode"])
        except Exception as exc:
            logger.debug("Fallback to default mode for user %s: %s", user_id, exc)
        return "note"

    def set_user_mode(self, user_id: int, mode: str) -> None:
        """Persist user's processing mode in Supabase."""
        payload = {
            "user_id": user_id,
            "mode": mode,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self.client.table("user_settings").upsert(payload).execute()


def create_repository(config: AppConfig | None = None) -> NoteRepository:
    """Create a NoteRepository configured from AppConfig and SecretsManager."""
    from supabase import create_client

    cfg = config or get_config(require_bot_token=False)
    client = create_client(cfg.supabase_url, cfg.supabase_key)
    crypto = CryptoService(cfg.encryption_master_key)
    return NoteRepository(client=client, crypto=crypto, bucket_name=cfg.supabase_bucket)
