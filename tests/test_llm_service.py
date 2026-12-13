"""Tests for LLM JSON parsing, tag normalization, chunking, and Map-Reduce analysis."""

import json
import unittest

from voice_bot.llm_service import (
    OllamaLLMProvider,
    normalize_tags,
    parse_llm_analysis,
    split_text_into_chunks,
)


class _FakeOllamaClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        idx = len(self.calls)
        payload = {
            "title": f"Заголовок {idx}",
            "text": f"Очищенный текст {idx}",
            "summary": f"Суть {idx}",
            "tags": [f"тег{idx}", "общее"],
        }
        return {"response": json.dumps(payload, ensure_ascii=False)}


class LLMServiceTests(unittest.TestCase):
    def test_parse_json_and_fenced_json(self) -> None:
        raw = '```json\n{"title": "Покупки", "text": "Купить молоко.", "summary": "Молоко", "tags": ["#Дом", "Покупки", "дом"]}\n```'
        parsed = parse_llm_analysis(raw)
        self.assertEqual(parsed.title, "Покупки")
        self.assertEqual(parsed.text, "Купить молоко.")
        self.assertEqual(parsed.summary, "Молоко")
        self.assertEqual(parsed.tags, ["дом", "покупки"])

    def test_parse_multiline_key_value_fallback(self) -> None:
        raw = (
            "Title: [Встреча]\n"
            "Text: Первая строка.\n"
            "Вторая строка.\n"
            "Summary: Краткая суть\n"
            "Tags: [работа, проект]"
        )
        parsed = parse_llm_analysis(raw)
        self.assertEqual(parsed.title, "Встреча")
        self.assertEqual(parsed.text, "Первая строка.\nВторая строка.")
        self.assertEqual(parsed.summary, "Краткая суть")
        self.assertEqual(parsed.tags, ["работа", "проект"])

    def test_normalize_tags_cleans_and_deduplicates(self) -> None:
        self.assertEqual(normalize_tags("#ИИ, [Курсовая], ии,  "), ["ии", "курсовая"])
        self.assertEqual(normalize_tags([]), [])

    def test_split_text_into_chunks_respects_boundaries(self) -> None:
        text = "Первое предложение. Второе предложение. Третье предложение."
        chunks = split_text_into_chunks(text, max_chars=40)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(" ".join(chunks), text)

    def test_map_reduce_analysis_uses_json_schema(self) -> None:
        fake_client = _FakeOllamaClient()
        provider = OllamaLLMProvider(model="gemma4:e2b", client=fake_client)
        long_text = ("Предложение о курсовой работе по искусственному интеллекту. " * 20).strip()
        result = provider.analyze_text(long_text, mode="summary", max_chars_per_chunk=250)

        # Multiple chunk calls + 1 reduce call
        self.assertGreater(len(fake_client.calls), 2)
        self.assertIn("Очищенный текст 1", result.text)
        self.assertIn("общее", result.tags)
        self.assertEqual(fake_client.calls[0]["model"], "gemma4:e2b")
        self.assertIsInstance(fake_client.calls[0]["format"], dict)

    def test_answer_question_formats_context_notes(self) -> None:
        fake_client = _FakeOllamaClient()
        provider = OllamaLLMProvider(model="gemma4:e2b", client=fake_client)
        self.assertIn("не найдено", provider.answer_question("Вопрос?", []))

        provider.answer_question(
            "Когда сдача?",
            [{"created_at": "2026-12-05T10:00:00", "title": "Учеба", "cleaned_text": "В пятницу."}],
        )
        self.assertIn("В пятницу.", fake_client.calls[-1]["prompt"])


if __name__ == "__main__":
    unittest.main()
