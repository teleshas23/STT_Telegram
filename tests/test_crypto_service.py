"""Tests for AES-256-GCM per-user encryption and authentication guarantees."""

import unittest

from voice_bot.crypto_service import CryptoError, CryptoService


class CryptoServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.master_key = CryptoService.generate_master_key()
        self.crypto = CryptoService(self.master_key)

    def test_text_roundtrip_and_random_nonce(self) -> None:
        plaintext = "Личная заметка: пароль от сейфа не записывать!"
        c1 = self.crypto.encrypt_text(plaintext, user_id=42, field="cleaned_text")
        c2 = self.crypto.encrypt_text(plaintext, user_id=42, field="cleaned_text")

        self.assertTrue(c1.startswith("v1:"))
        self.assertNotEqual(c1, c2)
        self.assertNotIn("Личная", c1)
        self.assertEqual(self.crypto.decrypt_text(c1, user_id=42, field="cleaned_text"), plaintext)
        self.assertEqual(self.crypto.decrypt_text(c2, user_id=42, field="cleaned_text"), plaintext)

    def test_user_isolation_and_field_aad_binding(self) -> None:
        token = self.crypto.encrypt_text("Секрет", user_id=100, field="title")
        with self.assertRaises(CryptoError):
            self.crypto.decrypt_text(token, user_id=101, field="title")
        with self.assertRaises(CryptoError):
            self.crypto.decrypt_text(token, user_id=100, field="summary")

    def test_tampered_ciphertext_fails_gcm_auth(self) -> None:
        token = self.crypto.encrypt_text("Конфиденциально", user_id=7, field="text")
        flipped_char = "A" if token[-1] != "A" else "B"
        tampered = token[:-1] + flipped_char
        with self.assertRaises(CryptoError):
            self.crypto.decrypt_text(tampered, user_id=7, field="text")

    def test_json_and_bytes_roundtrip(self) -> None:
        tags = ["личное", "учеба", "ии"]
        enc_tags = self.crypto.encrypt_json(tags, user_id=55, field="tags")
        self.assertEqual(self.crypto.decrypt_json(enc_tags, user_id=55, field="tags"), tags)

        audio_bytes = b"OggS\x00\x02fake-audio-payload" * 10
        enc_audio = self.crypto.encrypt_bytes(audio_bytes, user_id=55, field="audio")
        self.assertTrue(enc_audio.startswith(b"SVN1"))
        self.assertNotIn(b"fake-audio", enc_audio)
        self.assertEqual(self.crypto.decrypt_bytes(enc_audio, user_id=55, field="audio"), audio_bytes)

        with self.assertRaises(CryptoError):
            self.crypto.decrypt_bytes(enc_audio, user_id=99, field="audio")

    def test_invalid_master_key_rejected(self) -> None:
        with self.assertRaises(CryptoError):
            CryptoService("not-valid-key")
        with self.assertRaises(CryptoError):
            CryptoService("AAAA")


if __name__ == "__main__":
    unittest.main()
