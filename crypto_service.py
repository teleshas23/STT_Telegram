"""AES-256-GCM client-side encryption with per-user HKDF-SHA256 key derivation."""

from __future__ import annotations

import base64
import binascii
import json
import os
from functools import lru_cache
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


TEXT_VERSION_PREFIX = "v1:"
BYTES_MAGIC = b"SVN1"
NONCE_SIZE = 12
KEY_SIZE = 32


class CryptoError(ValueError):
    """Raised when encryption/decryption input, key, or authentication tag is invalid."""


class CryptoService:
    """Provides authenticated AES-256-GCM encryption isolated per Telegram user_id."""

    def __init__(self, master_key_b64: str) -> None:
        try:
            raw = base64.urlsafe_b64decode(master_key_b64.strip().encode("ascii"))
        except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
            raise CryptoError("ENCRYPTION_MASTER_KEY должен быть корректным urlsafe-base64") from exc
        if len(raw) != KEY_SIZE:
            raise CryptoError(
                f"ENCRYPTION_MASTER_KEY должен быть длиной {KEY_SIZE} байта (получено {len(raw)})"
            )
        self._master_key = raw

    @staticmethod
    def generate_master_key() -> str:
        """Generate a cryptographically random 256-bit urlsafe-base64 key."""
        return base64.urlsafe_b64encode(os.urandom(KEY_SIZE)).decode("ascii")

    @lru_cache(maxsize=1024)
    def _derive_user_key(self, user_id: int, version: str = "v1") -> bytes:
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            raise CryptoError("user_id must be a positive integer")
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=KEY_SIZE,
            salt=f"smart-voice-notes:{user_id}".encode("utf-8"),
            info=f"aes-256-gcm:{version}".encode("utf-8"),
        )
        return hkdf.derive(self._master_key)

    @staticmethod
    def _build_aad(user_id: int, field: str) -> bytes:
        return f"u:{user_id}:f:{field}".encode("utf-8")

    def encrypt_bytes(self, data: bytes, user_id: int, field: str = "audio") -> bytes:
        """Encrypt arbitrary bytes for user_id with AES-256-GCM."""
        if not isinstance(data, (bytes, bytearray)):
            raise CryptoError("data must be bytes")
        key = self._derive_user_key(user_id)
        nonce = os.urandom(NONCE_SIZE)
        aad = self._build_aad(user_id, field)
        ciphertext = AESGCM(key).encrypt(nonce, bytes(data), aad)
        return BYTES_MAGIC + nonce + ciphertext

    def decrypt_bytes(self, blob: bytes, user_id: int, field: str = "audio") -> bytes:
        """Decrypt and verify bytes produced by encrypt_bytes."""
        min_len = len(BYTES_MAGIC) + NONCE_SIZE + 16
        if not isinstance(blob, (bytes, bytearray)) or len(blob) < min_len:
            raise CryptoError("Поврежденный или слишком короткий бинарный шифротекст")
        if not blob[: len(BYTES_MAGIC)] == BYTES_MAGIC:
            raise CryptoError("Неподдерживаемая версия формата шифрования")

        nonce_start = len(BYTES_MAGIC)
        nonce = bytes(blob[nonce_start : nonce_start + NONCE_SIZE])
        ciphertext = bytes(blob[nonce_start + NONCE_SIZE :])
        key = self._derive_user_key(user_id)
        aad = self._build_aad(user_id, field)
        try:
            return AESGCM(key).decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise CryptoError("Ошибка проверки подлинности или ключа при расшифровке данных") from exc

    def encrypt_text(self, plaintext: str, user_id: int, field: str = "text") -> str:
        """Encrypt a UTF-8 string into versioned token 'v1:<urlsafe_b64>'."""
        if plaintext is None:
            raise CryptoError("plaintext must not be None")
        key = self._derive_user_key(user_id)
        nonce = os.urandom(NONCE_SIZE)
        aad = self._build_aad(user_id, field)
        ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
        payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return f"{TEXT_VERSION_PREFIX}{payload}"

    def decrypt_text(self, token: str, user_id: int, field: str = "text") -> str:
        """Decrypt a versioned token created by encrypt_text."""
        if not isinstance(token, str) or not token.startswith(TEXT_VERSION_PREFIX):
            raise CryptoError("Некорректный формат зашифрованного текста")
        encoded = token[len(TEXT_VERSION_PREFIX) :]
        try:
            raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
        except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
            raise CryptoError("Некорректный base64 в зашифрованном поле") from exc
        if len(raw) < NONCE_SIZE + 16:
            raise CryptoError("Недостаточная длина зашифрованного поля")

        nonce = raw[:NONCE_SIZE]
        ciphertext = raw[NONCE_SIZE:]
        key = self._derive_user_key(user_id)
        aad = self._build_aad(user_id, field)
        try:
            decrypted = AESGCM(key).decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise CryptoError("Не удалось расшифровать поле: неверный ключ или данные изменены") from exc
        return decrypted.decode("utf-8")

    def encrypt_json(self, value: Any, user_id: int, field: str = "json") -> str:
        """Serialize value to compact JSON and encrypt it."""
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return self.encrypt_text(serialized, user_id=user_id, field=field)

    def decrypt_json(self, token: str, user_id: int, field: str = "json") -> Any:
        """Decrypt and deserialize JSON payload."""
        raw_json = self.decrypt_text(token, user_id=user_id, field=field)
        try:
            return json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise CryptoError("Поврежденный JSON после расшифровки") from exc
