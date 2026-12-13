"""Tests for Telegram-safe web URL helpers in the bot module."""

import unittest

from voice_bot.bot import _format_note_html, _is_public_web_url


class BotHelperTests(unittest.TestCase):
    def test_local_and_private_urls_are_not_public(self) -> None:
        for url in (
            "http://localhost:8501/?token=x",
            "http://127.0.0.1:8501/",
            "http://192.168.0.10:8501/",
            "http://10.0.0.5/",
            "http://[::1]:8501/",
            "http://notes.local/",
            "ftp://example.com/",
            "not-a-url",
        ):
            self.assertFalse(_is_public_web_url(url), url)

    def test_public_urls_are_accepted(self) -> None:
        for url in (
            "https://notes.example.com/?token=x",
            "http://example.com:8501/",
            "https://8.8.8.8/",
        ):
            self.assertTrue(_is_public_web_url(url), url)

    def test_note_html_omits_localhost_anchor(self) -> None:
        local = "http://localhost:8501/?token=abc"
        rendered = _format_note_html(
            title="Тест",
            summary="Суть",
            tags=["тег"],
            mode="note",
            web_link=local,
        )
        self.assertNotIn("<a href=", rendered)
        self.assertIn("/link", rendered)

        public = "https://notes.example.com/?token=abc"
        rendered_public = _format_note_html(
            title="Тест",
            summary="Суть",
            tags=["тег"],
            mode="note",
            web_link=public,
        )
        self.assertIn('href="https://notes.example.com/?token=abc"', rendered_public)


if __name__ == "__main__":
    unittest.main()
