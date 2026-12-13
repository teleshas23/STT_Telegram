"""LLM text post-processing, structured JSON parsing, modes, and chunking for Gemma 4."""

from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

try:
    from .config import AppConfig, get_config
except ImportError:
    from config import AppConfig, get_config


logger = logging.getLogger(__name__)


PROMPT_MODES: dict[str, dict[str, str]] = {
    "note": {
        "label": "📝 Заметка",
        "instruction": (
            "Исправь опечатки и ошибки распознавания речи, расставь знаки препинания, "
            "удали слова-паразиты ('ээ', 'мм', 'ну типа'), сохранив смысл и авторский стиль."
        ),
    },
    "todo": {
        "label": "✅ Список задач",
        "instruction": (
            "Преобразуй речь в четкий список конкретных задач и договоренностей в поле 'text' "
            "(формат маркеров '- [ ] Задача (срок, если упомянут)'). Не выдумывай задачи, которых не было."
        ),
    },
    "summary": {
        "label": "📚 Конспект",
        "instruction": (
            "Структурируй речь в компактный конспект с ключевыми тезисами и выводами "
            "(маркированные пункты) без воды и повторов."
        ),
    },
    "post": {
        "label": "✉️ Сообщение / Пост",
        "instruction": (
            "Оформи надиктованную мысль как готовый, грамотный и связный текст сообщения или поста, "
            "готовый к отправке без дальнейших правок."
        ),
    },
}

DEFAULT_MODE = "note"

NOTE_ANALYSIS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Краткий заголовок заметки (3-7 слов)"},
        "text": {"type": "string", "description": "Полностью обработанный и исправленный текст"},
        "summary": {"type": "string", "description": "Краткая суть заметки в 1-2 предложениях"},
        "tags": {
            "type": "array",
            "items": {"type": "string"},
            "description": "От 1 до 5 коротких тематических тегов в нижнем регистре без символа #",
        },
    },
    "required": ["title", "text", "summary", "tags"],
}


@dataclass(frozen=True)
class NoteAnalysis:
    """Structured analysis result returned by LLM."""

    title: str
    text: str
    summary: str
    tags: list[str] = field(default_factory=list)


def normalize_tags(raw_tags: Any, *, max_tags: int = 5) -> list[str]:
    """Clean, normalize, and deduplicate tag strings."""
    if isinstance(raw_tags, str):
        candidates = [part.strip() for part in raw_tags.split(",")]
    elif isinstance(raw_tags, list):
        candidates = [str(item).strip() for item in raw_tags]
    else:
        return []

    seen: set[str] = set()
    cleaned: list[str] = []
    for tag in candidates:
        t = tag.strip("[]#\"' ").lower()
        t = re.sub(r"\s+", "_", t)
        if not t or t in seen:
            continue
        seen.add(t)
        cleaned.append(t)
        if len(cleaned) >= max_tags:
            break
    return cleaned


def split_text_into_chunks(text: str, max_chars: int = 3500) -> list[str]:
    """Split long transcript into chunks on sentence/whitespace boundaries."""
    stripped = text.strip()
    if not stripped:
        return []
    if max_chars <= 0 or len(stripped) <= max_chars:
        return [stripped]

    chunks: list[str] = []
    cursor = 0
    total = len(stripped)
    while cursor < total:
        end = min(cursor + max_chars, total)
        if end < total:
            # Prefer breaking at sentence boundary, then newline, then space
            window = stripped[cursor:end]
            split_idx = max(
                window.rfind(". "),
                window.rfind("! "),
                window.rfind("? "),
                window.rfind("\n"),
            )
            if split_idx > max_chars // 3:
                end = cursor + split_idx + 1
            else:
                space_idx = window.rfind(" ")
                if space_idx > max_chars // 3:
                    end = cursor + space_idx
        part = stripped[cursor:end].strip()
        if part:
            chunks.append(part)
        cursor = end
        while cursor < total and stripped[cursor].isspace():
            cursor += 1
    return chunks


def _extract_json_block(raw_response: str) -> dict[str, Any] | None:
    text = raw_response.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


def _parse_key_value_fallback(raw_response: str, fallback_text: str) -> NoteAnalysis:
    title = "Новая заметка"
    summary = ""
    tags: list[str] = []
    text_lines: list[str] = []
    current_field: str | None = None

    for line in raw_response.splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith("title:"):
            title = stripped.split(":", 1)[1].strip("[] ") or title
            current_field = "title"
        elif lower.startswith("summary:"):
            summary = stripped.split(":", 1)[1].strip("[] ")
            current_field = "summary"
        elif lower.startswith("tags:"):
            tags = normalize_tags(stripped.split(":", 1)[1])
            current_field = "tags"
        elif lower.startswith("text:"):
            val = stripped.split(":", 1)[1].strip()
            if val:
                text_lines.append(val)
            current_field = "text"
        elif current_field == "text" and stripped:
            text_lines.append(stripped)
        elif current_field == "summary" and stripped:
            summary = f"{summary} {stripped}".strip()

    final_text = "\n".join(text_lines).strip() or fallback_text.strip()
    if not summary and final_text:
        summary = final_text[:180].rstrip() + ("..." if len(final_text) > 180 else "")
    return NoteAnalysis(title=title, text=final_text, summary=summary, tags=tags)


def parse_llm_analysis(raw_response: str, fallback_text: str = "") -> NoteAnalysis:
    """Parse structured JSON (or fallback key-value text) returned by the LLM."""
    data = _extract_json_block(raw_response)
    if data is None:
        return _parse_key_value_fallback(raw_response, fallback_text)

    title = str(data.get("title") or "").strip("[] ") or "Новая заметка"
    text = str(data.get("text") or "").strip() or fallback_text.strip()
    summary = str(data.get("summary") or "").strip()
    if not summary and text:
        summary = text[:180].rstrip() + ("..." if len(text) > 180 else "")
    tags = normalize_tags(data.get("tags", []))
    return NoteAnalysis(title=title, text=text, summary=summary, tags=tags)


def build_analysis_prompt(raw_text: str, *, mode: str = DEFAULT_MODE, context: str = "") -> str:
    """Construct the structured analysis prompt for the given processing mode."""
    mode_cfg = PROMPT_MODES.get(mode, PROMPT_MODES[DEFAULT_MODE])
    context_block = f"КОНТЕКСТ ПРЕДЫДУЩИХ ЗАМЕТОК ПОЛЬЗОВАТЕЛЯ:\n{context}\n\n" if context else ""
    return (
        "Ты — точный русскоязычный редактор голосовых заметок.\n"
        f"РЕЖИМ РАБОТЫ ({mode_cfg['label']}): {mode_cfg['instruction']}\n"
        "ПРАВИЛА:\n"
        "1. Исправляй ошибки распознавания речи по смыслу, но НЕ выдумывай факты.\n"
        "2. Ответь СТРОГО валидным JSON с ключами: title, text, summary, tags.\n"
        "3. Поле tags — массив из 1-4 коротких тегов на русском/английском в нижнем регистре без '#'.\n\n"
        f"{context_block}"
        f"РАСШИФРОВКА РЕЧИ:\n{raw_text}"
    )


class BaseLLMProvider(ABC):
    """Abstract interface for note post-processing and RAG question answering."""

    @abstractmethod
    def analyze_text(
        self,
        raw_text: str,
        *,
        mode: str = DEFAULT_MODE,
        context: str = "",
        max_chars_per_chunk: int = 3500,
    ) -> NoteAnalysis:
        """Process raw STT transcript into NoteAnalysis."""

    @abstractmethod
    def answer_question(self, question: str, notes: list[dict[str, Any]]) -> str:
        """Answer a user question grounded in retrieved personal notes."""


class OllamaLLMProvider(BaseLLMProvider):
    """Local Ollama provider optimized for Gemma 4 E2B/E4B with JSON schema output."""

    def __init__(
        self,
        *,
        model: str = "gemma4:e2b",
        num_ctx: int = 4096,
        temperature: float = 0.1,
        keep_alive: str = "5m",
        client: Any = None,
    ) -> None:
        self.model = model
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.keep_alive = keep_alive
        self._client = client

    def _get_ollama(self):
        if self._client is not None:
            return self._client
        import ollama

        return ollama

    def _generate_json(self, prompt: str) -> str:
        ollama_client = self._get_ollama()
        response = ollama_client.generate(
            model=self.model,
            prompt=prompt,
            format=NOTE_ANALYSIS_JSON_SCHEMA,
            keep_alive=self.keep_alive,
            options={
                "temperature": self.temperature,
                "top_p": 0.9,
                "num_ctx": self.num_ctx,
            },
        )
        return str(response["response"])

    def _generate_text(self, prompt: str) -> str:
        ollama_client = self._get_ollama()
        response = ollama_client.generate(
            model=self.model,
            prompt=prompt,
            keep_alive=self.keep_alive,
            options={
                "temperature": 0.2,
                "top_p": 0.9,
                "num_ctx": self.num_ctx,
            },
        )
        return str(response["response"]).strip()

    def analyze_text(
        self,
        raw_text: str,
        *,
        mode: str = DEFAULT_MODE,
        context: str = "",
        max_chars_per_chunk: int = 3500,
    ) -> NoteAnalysis:
        chunks = split_text_into_chunks(raw_text, max_chars=max_chars_per_chunk)
        if not chunks:
            return NoteAnalysis(title="Пустая заметка", text="", summary="", tags=[])

        if len(chunks) == 1:
            prompt = build_analysis_prompt(chunks[0], mode=mode, context=context)
            raw_resp = self._generate_json(prompt)
            return parse_llm_analysis(raw_resp, fallback_text=chunks[0])

        # Map-Reduce over long recordings
        chunk_analyses: list[NoteAnalysis] = []
        running_context = context
        for chunk in chunks:
            prompt = build_analysis_prompt(chunk, mode=mode, context=running_context)
            parsed = parse_llm_analysis(self._generate_json(prompt), fallback_text=chunk)
            chunk_analyses.append(parsed)
            running_context = parsed.summary

        combined_text = "\n\n".join(item.text for item in chunk_analyses if item.text).strip()
        combined_summaries = "\n".join(
            f"- {item.summary}" for item in chunk_analyses if item.summary
        )
        reduce_prompt = (
            "Объедини краткие выжимки частей одной длинной заметки в единый результат.\n"
            "Ответь СТРОГО валидным JSON с ключами: title, text, summary, tags.\n"
            "В поле text оставь краткое связное резюме всего документа.\n\n"
            f"ЧАСТИ:\n{combined_summaries}"
        )
        merged = parse_llm_analysis(self._generate_json(reduce_prompt), fallback_text=combined_summaries)
        all_tags = normalize_tags([t for item in chunk_analyses for t in item.tags] + merged.tags)
        return NoteAnalysis(
            title=merged.title,
            text=combined_text or merged.text,
            summary=merged.summary,
            tags=all_tags,
        )

    def answer_question(self, question: str, notes: list[dict[str, Any]]) -> str:
        if not notes:
            return "По вашему запросу подходящих заметок пока не найдено."

        context_lines: list[str] = []
        for idx, note in enumerate(notes, start=1):
            created = str(note.get("created_at") or "")[:10]
            title = note.get("title") or "Без названия"
            body = note.get("cleaned_text") or note.get("summary") or ""
            context_lines.append(f"[{idx}] ({created}) {title}:\n{body[:1500]}")

        prompt = (
            "Ты — личный ассистент пользователя по его голосовым заметкам.\n"
            "Отвечай ТОЛЬКО на основе фрагментов заметок ниже. Если ответа там нет — честно скажи об этом.\n"
            "Укажи номера/названия заметок, на которые опираешься.\n\n"
            f"ЗАМЕТКИ:\n{chr(10).join(context_lines)}\n\n"
            f"ВОПРОС ПОЛЬЗОВАТЕЛЯ: {question}"
        )
        return self._generate_text(prompt)


def create_llm_provider(config: AppConfig | None = None) -> BaseLLMProvider:
    """Create configured LLM provider."""
    cfg = config or get_config(require_bot_token=False)
    return OllamaLLMProvider(
        model=cfg.llm_model,
        num_ctx=cfg.llm_num_ctx,
        temperature=cfg.llm_temperature,
        keep_alive=cfg.llm_keep_alive,
    )
