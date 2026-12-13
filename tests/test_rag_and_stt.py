"""Tests for local private RAG vector index and STT audio preprocessing."""

import hashlib
import sqlite3
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voice_bot.rag_service import BaseEmbedder, HashedNgramEmbedder, LocalVectorIndex
from voice_bot.stt_service import (
    FasterWhisperSTTProvider,
    STTError,
    convert_media_to_wav16k,
    load_wav16k_mono_float32,
)


class _FailingEmbedder(BaseEmbedder):
    model_name = "broken-ollama"

    def embed(self, text: str) -> list[float]:
        raise ConnectionError("Ollama unreachable")


class RagAndSTTTests(unittest.TestCase):
    def test_rag_stores_no_plaintext_and_ranks_relevant_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "rag.sqlite3")
            rag = LocalVectorIndex(db_path=db_path, embedder=HashedNgramEmbedder())

            notes = [
                {
                    "id": "n1",
                    "title": "Покупки",
                    "summary": "Купить молоко и хлеб",
                    "cleaned_text": "Зайти в магазин за молоком и свежим хлебом.",
                    "tags": ["дом"],
                },
                {
                    "id": "n2",
                    "title": "Курсовая по ИИ",
                    "summary": "Внедрить Whisper и Gemma 4 в проект",
                    "cleaned_text": "Для курсовой работы подготовить презентацию про нейросети и AES-256.",
                    "tags": ["учеба", "ии"],
                },
            ]

            top = rag.sync_and_search(42, "что нужно сделать для курсовой про нейросети?", notes, top_k=1)
            self.assertEqual([n["id"] for n in top], ["n2"])

            # Verify no plaintext string exists inside local SQLite file
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute("select user_id, note_id, embed_model from rag_vectors").fetchall()
                self.assertEqual(len(rows), 2)
            raw_db_bytes = Path(db_path).read_bytes()
            self.assertNotIn("курсовой".encode("utf-8"), raw_db_bytes)
            self.assertNotIn("молоко".encode("utf-8"), raw_db_bytes)

            rag.remove_note(42, "n2")
            self.assertEqual([nid for nid, _ in rag.search_note_ids(42, "курсовая", top_k=5)], ["n1"])

    def test_rag_falls_back_when_primary_embedder_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "rag.sqlite3")
            rag = LocalVectorIndex(
                db_path=db_path,
                embedder=_FailingEmbedder(),
                fallback_embedder=HashedNgramEmbedder(),
            )
            rag.index_note(1, "note-a", "экзамен по линейной алгебре в пятницу")
            hits = rag.search_note_ids(1, "линейная алгебра", top_k=1)
            self.assertEqual(hits[0][0], "note-a")

    def test_rag_reindexes_note_when_content_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "rag.sqlite3")
            rag = LocalVectorIndex(db_path=db_path, embedder=HashedNgramEmbedder())
            note = {
                "id": "n1",
                "title": "Покупки",
                "summary": "Купить молоко",
                "cleaned_text": "Молоко и хлеб",
                "tags": ["дом"],
            }

            def expected_hash(item: dict) -> str:
                combined = " ".join(
                    [
                        str(item.get("title") or ""),
                        str(item.get("summary") or ""),
                        str(item.get("cleaned_text") or ""),
                        " ".join(item.get("tags") or []),
                    ]
                )
                return hashlib.sha256(combined.encode("utf-8")).hexdigest()

            rag.sync_and_search(7, "покупки", [note], top_k=1)
            with sqlite3.connect(db_path) as conn:
                first_hash = conn.execute(
                    "select content_hash from rag_vectors where user_id = 7 and note_id = 'n1'"
                ).fetchone()[0]
            self.assertEqual(first_hash, expected_hash(note))

            changed = dict(note, cleaned_text="Молоко, хлеб и сыр")
            rag.sync_and_search(7, "покупки", [changed], top_k=1)
            with sqlite3.connect(db_path) as conn:
                second_hash = conn.execute(
                    "select content_hash from rag_vectors where user_id = 7 and note_id = 'n1'"
                ).fetchone()[0]
            self.assertNotEqual(first_hash, second_hash)
            self.assertEqual(second_hash, expected_hash(changed))

    def test_load_wav16k_mono_float32_reads_samples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "tone.wav"
            frames = b"\x10\x00" * 1600  # 1600 сэмплов по 16 тиков, 16-bit PCM
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(frames)

            audio = load_wav16k_mono_float32(str(wav_path))
            self.assertEqual(audio.shape, (1600,))
            self.assertAlmostEqual(float(audio[1]), 16 / 32768.0, places=6)

    def test_stt_ffmpeg_preprocessing_and_mocked_whisper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_wav = Path(tmp) / "input.wav"
            out_wav = Path(tmp) / "out.wav"
            with wave.open(str(src_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                wf.writeframes(b"\x00\x00" * 44100)

            duration = convert_media_to_wav16k(str(src_wav), str(out_wav))
            self.assertEqual(duration, 1)
            self.assertTrue(out_wav.exists())

            provider = FasterWhisperSTTProvider(model_size="small", device="cpu", compute_type="int8")
            fake_model = SimpleNamespace(
                transcribe=lambda *a, **kw: (
                    [SimpleNamespace(text=" Привет мир "), SimpleNamespace(text=" тест ")],
                    SimpleNamespace(language="ru"),
                )
            )
            with patch.object(provider, "_get_model", return_value=fake_model):
                res = provider.transcribe(str(src_wav))
            self.assertEqual(res.text, "Привет мир тест")
            self.assertEqual(res.language, "ru")
            self.assertEqual(res.duration_sec, 1)

    def test_stt_missing_file_raises(self) -> None:
        with self.assertRaises(STTError):
            convert_media_to_wav16k("/nonexistent/audio.ogg", "/tmp/unused.wav")


if __name__ == "__main__":
    unittest.main()
