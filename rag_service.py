"""Privacy-preserving local vector index for RAG over decrypted notes."""

from __future__ import annotations

import array
import contextlib
import hashlib
import logging
import math
import os
import re
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

try:
    from .config import AppConfig, get_config
except ImportError:
    from config import AppConfig, get_config


logger = logging.getLogger(__name__)


class BaseEmbedder(ABC):
    """Text embedding provider returning L2-normalized float vectors."""

    model_name: str

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        """Compute embedding vector for text."""


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if not a or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class HashedNgramEmbedder(BaseEmbedder):
    """Zero-dependency offline char n-gram hashed vector embedder (works for RU/EN)."""

    model_name = "hashed-ngram-512"

    def __init__(self, dims: int = 512) -> None:
        self.dims = dims

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dims
        cleaned = re.sub(r"\s+", " ", text.lower()).strip()
        if not cleaned:
            return vec

        tokens = re.findall(r"[a-zа-яё0-9]+", cleaned)
        features: list[str] = []
        for tok in tokens:
            features.append(f"w:{tok}")
            padded = f"^{tok}$"
            for n in (3, 4):
                if len(padded) >= n:
                    for i in range(len(padded) - n + 1):
                        features.append(padded[i : i + n])

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dims
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        return _l2_normalize(vec)


class OllamaEmbedder(BaseEmbedder):
    """Embedder using Ollama embeddings API with immediate VRAM unload (keep_alive=0)."""

    def __init__(self, model_name: str = "bge-m3", client: Any = None) -> None:
        self.model_name = f"ollama:{model_name}"
        self._raw_model = model_name
        self._client = client

    def embed(self, text: str) -> list[float]:
        client = self._client
        if client is None:
            import ollama

            client = ollama
        response = client.embeddings(
            model=self._raw_model,
            prompt=text,
            keep_alive=0,
        )
        emb = [float(x) for x in response["embedding"]]
        return _l2_normalize(emb)


class LocalVectorIndex:
    """Stores ONLY numeric embeddings keyed by (user_id, note_id); no plaintext in SQLite."""

    def __init__(
        self,
        db_path: str = "data/rag_index.sqlite3",
        embedder: BaseEmbedder | None = None,
        fallback_embedder: BaseEmbedder | None = None,
    ) -> None:
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.embedder = embedder or HashedNgramEmbedder()
        self.fallback_embedder = fallback_embedder or HashedNgramEmbedder()
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                create table if not exists rag_vectors (
                    user_id integer not null,
                    note_id text not null,
                    embed_model text not null,
                    vector_blob blob not null,
                    content_hash text not null default '',
                    updated_at text not null,
                    primary key (user_id, note_id)
                )
                """
            )
            existing_columns = {
                str(row[1]) for row in conn.execute("pragma table_info(rag_vectors)").fetchall()
            }
            if "content_hash" not in existing_columns:
                conn.execute(
                    "alter table rag_vectors add column content_hash text not null default ''"
                )

    @staticmethod
    def _content_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _compute_embedding(self, text: str) -> tuple[str, list[float]]:
        try:
            vec = self.embedder.embed(text)
            return self.embedder.model_name, vec
        except Exception as exc:
            if type(self.embedder) is not type(self.fallback_embedder):
                logger.warning(
                    "Embedder %s недоступен (%s), переключаюсь на %s",
                    self.embedder.model_name,
                    exc,
                    self.fallback_embedder.model_name,
                )
                return self.fallback_embedder.model_name, self.fallback_embedder.embed(text)
            raise

    @staticmethod
    def _encode_vector(vec: list[float]) -> bytes:
        arr = array.array("f", vec)
        return arr.tobytes()

    @staticmethod
    def _decode_vector(blob: bytes) -> list[float]:
        arr = array.array("f")
        arr.frombytes(blob)
        return list(arr)

    def index_note(self, user_id: int, note_id: str, searchable_text: str) -> None:
        """Compute and upsert embedding for one note."""
        if not note_id or not searchable_text.strip():
            return
        model_name, vec = self._compute_embedding(searchable_text)
        content_hash = self._content_hash(searchable_text)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                insert into rag_vectors
                    (user_id, note_id, embed_model, vector_blob, content_hash, updated_at)
                values (?, ?, ?, ?, ?, ?)
                on conflict(user_id, note_id) do update set
                    embed_model = excluded.embed_model,
                    vector_blob = excluded.vector_blob,
                    content_hash = excluded.content_hash,
                    updated_at = excluded.updated_at
                """,
                (user_id, note_id, model_name, self._encode_vector(vec), content_hash, now_iso),
            )

    def remove_note(self, user_id: int, note_id: str) -> None:
        """Remove vector when note is deleted."""
        with self._connect() as conn:
            conn.execute(
                "delete from rag_vectors where user_id = ? and note_id = ?",
                (user_id, note_id),
            )

    def search_note_ids(
        self,
        user_id: int,
        query: str,
        *,
        top_k: int = 3,
    ) -> list[tuple[str, float]]:
        """Return top_k (note_id, similarity_score) pairs for user_id."""
        if not query.strip():
            return []
        model_name, query_vec = self._compute_embedding(query)
        with self._connect() as conn:
            rows = conn.execute(
                """
                select note_id, vector_blob
                from rag_vectors
                where user_id = ? and embed_model = ?
                """,
                (user_id, model_name),
            ).fetchall()

        scored: list[tuple[str, float]] = []
        for note_id, blob in rows:
            score = cosine_similarity(query_vec, self._decode_vector(blob))
            scored.append((str(note_id), score))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[: max(1, top_k)]

    def sync_and_search(
        self,
        user_id: int,
        query: str,
        decrypted_notes: list[dict[str, Any]],
        *,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        """Ensure decrypted notes are indexed under current embedder, then return top_k notes."""
        model_name, query_vec = self._compute_embedding(query)
        with self._connect() as conn:
            existing = {
                str(row[0]): (str(row[1]), str(row[2]))
                for row in conn.execute(
                    "select note_id, embed_model, content_hash from rag_vectors where user_id = ?",
                    (user_id,),
                ).fetchall()
            }

        notes_by_id: dict[str, dict[str, Any]] = {}
        for note in decrypted_notes:
            nid = str(note.get("id") or "")
            if not nid:
                continue
            notes_by_id[nid] = note
            combined = " ".join(
                [
                    str(note.get("title") or ""),
                    str(note.get("summary") or ""),
                    str(note.get("cleaned_text") or ""),
                    " ".join(note.get("tags") or []),
                ]
            )
            expected = (model_name, self._content_hash(combined))
            if existing.get(nid) != expected:
                self.index_note(user_id, nid, combined)

        with self._connect() as conn:
            rows = conn.execute(
                "select note_id, vector_blob from rag_vectors where user_id = ? and embed_model = ?",
                (user_id, model_name),
            ).fetchall()

        scored: list[tuple[str, float]] = []
        for nid, blob in rows:
            if str(nid) in notes_by_id:
                score = cosine_similarity(query_vec, self._decode_vector(blob))
                scored.append((str(nid), score))

        scored.sort(key=lambda item: item[1], reverse=True)
        return [notes_by_id[nid] for nid, _ in scored[: max(1, top_k)]]


def create_rag_index(config: AppConfig | None = None) -> LocalVectorIndex:
    """Create LocalVectorIndex configured to try OllamaEmbedder and fall back safely."""
    cfg = config or get_config(require_bot_token=False)
    primary: BaseEmbedder = (
        OllamaEmbedder(cfg.ollama_embed_model)
        if cfg.ollama_embed_model
        else HashedNgramEmbedder()
    )
    return LocalVectorIndex(
        db_path=cfg.local_vector_db_path,
        embedder=primary,
        fallback_embedder=HashedNgramEmbedder(),
    )
