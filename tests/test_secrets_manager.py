"""Tests for SecretsManager backends and AppConfig loading."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voice_bot.config import load_config
from voice_bot.crypto_service import CryptoService
from voice_bot.secrets_manager import (
    SERVICE_NAME,
    FileSecretsBackend,
    KeyringBackend,
    SecretNotFoundError,
    SecretsBackendError,
    SecretsManager,
)


class _FakeKeyringModule:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, key: str):
        return self.store.get((service, key))

    def set_password(self, service: str, key: str, value: str) -> None:
        self.store[(service, key)] = value

    def delete_password(self, service: str, key: str) -> None:
        self.store.pop((service, key), None)


class SecretsManagerTests(unittest.TestCase):
    def test_docker_secrets_file_backend_reads_upper_and_lower(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "bot_token").write_text("  123:abc \n", encoding="utf-8")
            Path(tmp, "SUPABASE_URL").write_text("https://example.supabase.co", encoding="utf-8")
            backend = FileSecretsBackend(tmp)
            self.assertEqual(backend.get("BOT_TOKEN"), "123:abc")
            self.assertEqual(backend.get("SUPABASE_URL"), "https://example.supabase.co")
            self.assertIsNone(backend.get("MISSING_KEY"))

    def test_auto_mode_prefers_docker_secrets_then_env_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "bot_token").write_text("from-docker", encoding="utf-8")
            with patch.dict(
                os.environ,
                {
                    "SECRETS_BACKEND": "auto",
                    "DOCKER_SECRETS_DIR": tmp,
                    "SECRETS_ALLOW_ENV": "1",
                    "BOT_TOKEN": "from-env",
                    "SUPABASE_KEY": "env-key",
                },
                clear=False,
            ):
                # Изолируем тест от реального системного keyring разработчика.
                with patch.object(KeyringBackend, "get", return_value=None):
                    sm = SecretsManager()
                    self.assertEqual(sm.get_secret("BOT_TOKEN"), "from-docker")
                    self.assertEqual(sm.get_secret("SUPABASE_KEY"), "env-key")

    def test_missing_required_secret_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(
                os.environ,
                {"SECRETS_BACKEND": "docker_secrets", "DOCKER_SECRETS_DIR": tmp},
                clear=False,
            ):
                sm = SecretsManager()
                with self.assertRaises(SecretNotFoundError):
                    sm.get_secret("BOT_TOKEN", required=True)
                self.assertIsNone(sm.get_secret("BOT_TOKEN", required=False))

    def test_invalid_backend_raises(self) -> None:
        with self.assertRaises(SecretsBackendError):
            SecretsManager(backend_mode="unknown_backend")

    def test_load_config_reads_secrets_and_parses_allowlist(self) -> None:
        master_key = CryptoService.generate_master_key()
        with tempfile.TemporaryDirectory() as tmp:
            secrets_dir = Path(tmp) / "secrets"
            secrets_dir.mkdir()
            (secrets_dir / "bot_token").write_text("tok", encoding="utf-8")
            (secrets_dir / "supabase_url").write_text("https://x.supabase.co", encoding="utf-8")
            (secrets_dir / "supabase_key").write_text("supa-key", encoding="utf-8")
            (secrets_dir / "encryption_master_key").write_text(master_key, encoding="utf-8")
            (secrets_dir / "webapp_token_secret").write_text("web-sec", encoding="utf-8")

            with patch.dict(
                os.environ,
                {
                    "SECRETS_BACKEND": "docker_secrets",
                    "DOCKER_SECRETS_DIR": str(secrets_dir),
                    "TEMP_DIR": str(Path(tmp) / "temp_audio"),
                    "DATA_DIR": str(Path(tmp) / "data"),
                    "ALLOWED_USER_IDS": "101, 202,303",
                },
                clear=False,
            ):
                cfg = load_config()
                self.assertEqual(cfg.bot_token, "tok")
                self.assertEqual(cfg.allowed_user_ids, frozenset({101, 202, 303}))
                self.assertEqual(cfg.llm_model, "gemma4:e2b")

    def test_keyring_backend_set_get_delete(self) -> None:
        fake_kr = _FakeKeyringModule()
        with patch.object(KeyringBackend, "_import_keyring", return_value=(fake_kr, RuntimeError)):
            sm = SecretsManager(backend_mode="keyring")
            sm.set_secret("BOT_TOKEN", "  999:secret  ")
            self.assertEqual(sm.get_secret("BOT_TOKEN"), "999:secret")
            self.assertEqual(fake_kr.store[(SERVICE_NAME, "BOT_TOKEN")], "999:secret")
            sm.delete_secret("BOT_TOKEN")
            self.assertFalse(sm.has_secret("BOT_TOKEN"))


if __name__ == "__main__":
    unittest.main()
