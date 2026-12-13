"""Unified secrets management supporting OS keyring, Docker Secrets, systemd, and env."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path


SERVICE_NAME = "smart_voice_notes"


class SecretNotFoundError(RuntimeError):
    """Raised when a required secret is missing from all configured backends."""


class SecretsBackendError(RuntimeError):
    """Raised when the selected secrets backend is unavailable or misconfigured."""


class SecretsBackend(ABC):
    """Abstract interface for reading and writing application secrets."""

    @abstractmethod
    def get(self, name: str) -> str | None:
        """Return secret value or None if absent."""

    def set(self, name: str, value: str) -> None:
        """Persist secret value if supported by the backend."""
        raise NotImplementedError(f"{type(self).__name__} is read-only")

    def delete(self, name: str) -> None:
        """Delete secret value if supported by the backend."""
        raise NotImplementedError(f"{type(self).__name__} is read-only")


class KeyringBackend(SecretsBackend):
    """Desktop secret storage via Python keyring (Ubuntu SecretService / KWallet / Windows)."""

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        self.service_name = service_name

    @staticmethod
    def _import_keyring():
        try:
            import keyring
            from keyring.errors import KeyringError
            return keyring, KeyringError
        except ImportError as exc:
            raise SecretsBackendError(
                "Пакет 'keyring' не установлен. Установите: pip install keyring"
            ) from exc

    def get(self, name: str) -> str | None:
        keyring, KeyringError = self._import_keyring()
        try:
            value = keyring.get_password(self.service_name, name)
            return value.strip() if isinstance(value, str) and value.strip() else None
        except KeyringError as exc:
            raise SecretsBackendError(
                "Keyring недоступен (на headless Ubuntu Server/Docker используйте "
                "SECRETS_BACKEND=docker_secrets или systemd)."
            ) from exc

    def set(self, name: str, value: str) -> None:
        if not value or not value.strip():
            raise ValueError(f"Secret '{name}' must not be empty")
        keyring, KeyringError = self._import_keyring()
        try:
            keyring.set_password(self.service_name, name, value.strip())
        except KeyringError as exc:
            raise SecretsBackendError(f"Не удалось сохранить '{name}' в keyring: {exc}") from exc

    def delete(self, name: str) -> None:
        keyring, KeyringError = self._import_keyring()
        try:
            if keyring.get_password(self.service_name, name) is not None:
                keyring.delete_password(self.service_name, name)
        except KeyringError as exc:
            raise SecretsBackendError(f"Не удалось удалить '{name}' из keyring: {exc}") from exc


class FileSecretsBackend(SecretsBackend):
    """Reads secrets from Docker Secrets (/run/secrets) or systemd LoadCredential."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def get(self, name: str) -> str | None:
        if not self.directory.is_dir():
            return None
        for candidate in (name, name.lower()):
            secret_path = self.directory / candidate
            if secret_path.is_file():
                value = secret_path.read_text(encoding="utf-8").strip()
                if value:
                    return value
        return None


class EnvSecretsBackend(SecretsBackend):
    """Reads secrets from process environment variables."""

    def get(self, name: str) -> str | None:
        value = os.getenv(name)
        return value.strip() if value and value.strip() else None


class SecretsManager:
    """Facade selecting and querying secret backends safely."""

    def __init__(
        self,
        backend_mode: str | None = None,
        service_name: str = SERVICE_NAME,
        allow_env_fallback: bool | None = None,
    ) -> None:
        self.backend_mode = (backend_mode or os.getenv("SECRETS_BACKEND", "auto")).lower()
        self.service_name = service_name
        if allow_env_fallback is None:
            allow_env_fallback = os.getenv("SECRETS_ALLOW_ENV", "0") == "1"
        self.allow_env_fallback = allow_env_fallback
        self._backends = self._build_backends()

    def _build_backends(self) -> list[SecretsBackend]:
        docker_dir = os.getenv("DOCKER_SECRETS_DIR", "/run/secrets")
        systemd_dir = os.getenv("CREDENTIALS_DIRECTORY", "")

        if self.backend_mode == "keyring":
            return [KeyringBackend(self.service_name)]
        if self.backend_mode == "docker_secrets":
            return [FileSecretsBackend(docker_dir)]
        if self.backend_mode == "systemd":
            if not systemd_dir:
                raise SecretsBackendError("CREDENTIALS_DIRECTORY is not set for systemd backend")
            return [FileSecretsBackend(systemd_dir)]
        if self.backend_mode == "env":
            return [EnvSecretsBackend()]
        if self.backend_mode != "auto":
            raise SecretsBackendError(f"Неизвестный SECRETS_BACKEND: {self.backend_mode}")

        backends: list[SecretsBackend] = [FileSecretsBackend(docker_dir)]
        if systemd_dir:
            backends.append(FileSecretsBackend(systemd_dir))
        backends.append(KeyringBackend(self.service_name))
        if self.allow_env_fallback:
            backends.append(EnvSecretsBackend())
        return backends

    def get_secret(
        self,
        name: str,
        *,
        required: bool = True,
        default: str | None = None,
    ) -> str | None:
        """Fetch a secret from the configured backend chain."""
        last_error: SecretsBackendError | None = None
        for backend in self._backends:
            try:
                value = backend.get(name)
            except SecretsBackendError as exc:
                last_error = exc
                continue
            if value is not None:
                return value

        if not required:
            return default
        if last_error is not None and len(self._backends) == 1:
            raise last_error
        raise SecretNotFoundError(
            f"Секрет '{name}' не найден (backend={self.backend_mode}). "
            "Запустите 'python setup_secrets.py' для сохранения секретов в keyring."
        )

    def set_secret(self, name: str, value: str) -> None:
        """Store a secret in the primary writable backend (keyring)."""
        for backend in self._backends:
            try:
                backend.set(name, value)
                return
            except NotImplementedError:
                continue
        raise SecretsBackendError("Нет доступного backend для записи секретов")

    def delete_secret(self, name: str) -> None:
        """Remove a secret from writable backends."""
        for backend in self._backends:
            try:
                backend.delete(name)
                return
            except NotImplementedError:
                continue
        raise SecretsBackendError("Нет доступного backend для удаления секретов")

    def has_secret(self, name: str) -> bool:
        """Return True if the secret is configured and readable."""
        return self.get_secret(name, required=False) is not None
