"""Tests for encrypted NoteRepository verifying zero plaintext reaches Supabase."""

import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from voice_bot.crypto_service import CryptoService
from voice_bot.database import NoteRepository


class _FakeStorageBucket:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def upload(self, path: str, data: bytes, file_options: dict | None = None) -> None:
        self.files[path] = data

    def download(self, path: str) -> bytes:
        return self.files[path]

    def remove(self, paths: list[str]) -> None:
        for p in paths:
            self.files.pop(p, None)


class _FakeStorage:
    def __init__(self) -> None:
        self.buckets: dict[str, _FakeStorageBucket] = {}

    def from_(self, bucket: str) -> _FakeStorageBucket:
        return self.buckets.setdefault(bucket, _FakeStorageBucket())


class _FakeQuery:
    def __init__(self, rows: list[dict], op: str = "select", payload: dict | None = None) -> None:
        self._rows = rows
        self._op = op
        self._payload = payload or {}
        self._filters: list[tuple[str, object]] = []
        self._limit: int | None = None
        self._desc = False

    def select(self, *_args) -> "_FakeQuery":
        return self

    def eq(self, col: str, val: object) -> "_FakeQuery":
        self._filters.append((col, val))
        return self

    def order(self, _col: str, desc: bool = False) -> "_FakeQuery":
        self._desc = desc
        return self

    def limit(self, n: int) -> "_FakeQuery":
        self._limit = n
        return self

    def _matches(self, row: dict) -> bool:
        return all(row.get(k) == v for k, v in self._filters)

    def execute(self):
        if self._op == "insert":
            row = {"id": str(uuid.uuid4()), **self._payload}
            self._rows.append(row)
            return SimpleNamespace(data=[dict(row)])

        if self._op == "upsert":
            pk = self._payload.get("user_id")
            for existing in self._rows:
                if existing.get("user_id") == pk:
                    existing.update(self._payload)
                    return SimpleNamespace(data=[dict(existing)])
            self._rows.append(dict(self._payload))
            return SimpleNamespace(data=[dict(self._payload)])

        if self._op == "update":
            updated = []
            for row in self._rows:
                if self._matches(row):
                    row.update(self._payload)
                    updated.append(dict(row))
            return SimpleNamespace(data=updated)

        if self._op == "delete":
            kept = []
            removed = []
            for row in self._rows:
                if self._matches(row):
                    removed.append(row)
                else:
                    kept.append(row)
            self._rows[:] = kept
            return SimpleNamespace(data=removed)

        matched = [dict(r) for r in self._rows if self._matches(r)]
        if self._desc:
            matched.reverse()
        if self._limit is not None:
            matched = matched[: self._limit]
        return SimpleNamespace(data=matched)


class _FakeTable:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def select(self, *args) -> _FakeQuery:
        return _FakeQuery(self.rows, op="select")

    def insert(self, payload: dict) -> _FakeQuery:
        return _FakeQuery(self.rows, op="insert", payload=payload)

    def upsert(self, payload: dict) -> _FakeQuery:
        return _FakeQuery(self.rows, op="upsert", payload=payload)

    def update(self, payload: dict) -> _FakeQuery:
        return _FakeQuery(self.rows, op="update", payload=payload)

    def delete(self) -> _FakeQuery:
        return _FakeQuery(self.rows, op="delete")


class _FakeSupabaseClient:
    def __init__(self) -> None:
        self.tables: dict[str, _FakeTable] = {}
        self.storage = _FakeStorage()

    def table(self, name: str) -> _FakeTable:
        return self.tables.setdefault(name, _FakeTable())


class DatabaseRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _FakeSupabaseClient()
        self.crypto = CryptoService(CryptoService.generate_master_key())
        self.repo = NoteRepository(self.client, self.crypto, bucket_name="voice-notes")

    def test_end_to_end_encrypted_crud_and_storage_cleanup(self) -> None:
        user_id = 777
        secret_phrase = "секретный банковский пин"
        raw_audio = b"OggS-sensitive-voice-data"

        with tempfile.TemporaryDirectory() as tmp:
            audio_file = Path(tmp) / "voice.ogg"
            audio_file.write_bytes(raw_audio)
            storage_path = self.repo.upload_encrypted_audio(str(audio_file), user_id)

        # Stored audio blob must be encrypted
        stored_blob = self.client.storage.from_("voice-notes").files[storage_path]
        self.assertTrue(stored_blob.startswith(b"SVN1"))
        self.assertNotIn(b"sensitive-voice", stored_blob)
        self.assertEqual(self.repo.download_decrypted_audio(storage_path, user_id), raw_audio)

        saved = self.repo.save_note(
            user_id=user_id,
            title="Личное",
            raw_text=secret_phrase,
            cleaned_text="Личный текст.",
            summary="Кратко",
            tags=["приват"],
            storage_path=storage_path,
            duration_sec=12,
            mode="note",
        )
        note_id = saved["id"]

        # Verify database row contains ONLY ciphertext for sensitive fields
        db_row = self.client.table("notes").rows[0]
        self.assertTrue(db_row["raw_text_enc"].startswith("v1:"))
        self.assertNotIn(secret_phrase, str(db_row))

        # Fetch decrypts cleanly
        notes = self.repo.fetch_notes(user_id)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["raw_text"], secret_phrase)
        self.assertEqual(notes[0]["tags"], ["приват"])

        # Another user cannot fetch or decrypt it
        self.assertEqual(self.repo.fetch_notes(888), [])
        self.assertIsNone(self.repo.get_note(note_id, 888))

        # Update and favorite toggle
        self.assertTrue(self.repo.toggle_favorite(note_id, user_id))
        updated = self.repo.update_note(note_id, user_id, title="Обновлено", tags=["новое"])
        self.assertEqual(updated["title"], "Обновлено")
        self.assertEqual(updated["tags"], ["новое"])
        self.assertTrue(updated["is_favorite"])

        # Delete cleans both DB row and Storage file
        self.assertTrue(self.repo.delete_note(note_id, user_id))
        self.assertEqual(self.client.table("notes").rows, [])
        self.assertEqual(self.client.storage.from_("voice-notes").files, {})

    def test_user_mode_persistence(self) -> None:
        self.assertEqual(self.repo.get_user_mode(55), "note")
        self.repo.set_user_mode(55, "todo")
        self.assertEqual(self.repo.get_user_mode(55), "todo")


if __name__ == "__main__":
    unittest.main()
