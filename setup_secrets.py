"""Interactive CLI to provision and verify project secrets in OS keyring."""

from __future__ import annotations

import argparse
import getpass
import secrets
import sys

try:
    from .crypto_service import CryptoService
    from .secrets_manager import SecretsBackendError, SecretsManager
except ImportError:
    from crypto_service import CryptoService
    from secrets_manager import SecretsBackendError, SecretsManager


REQUIRED_SECRETS = (
    ("BOT_TOKEN", "Токен нового Telegram-бота от @BotFather", False),
    ("SUPABASE_URL", "URL проекта Supabase (https://<ref>.supabase.co)", False),
    ("SUPABASE_KEY", "API ключ Supabase (service_role или anon)", False),
    (
        "ENCRYPTION_MASTER_KEY",
        "Мастер-ключ AES-256 (Enter — сгенерировать автоматически)",
        True,
    ),
    (
        "WEBAPP_TOKEN_SECRET",
        "Секрет подписи токенов Web UI (Enter — сгенерировать автоматически)",
        True,
    ),
)


def check_secrets(sm: SecretsManager) -> int:
    """Check presence of all required secrets without revealing values."""
    missing = 0
    print(f"Проверка секретов (backend={sm.backend_mode}):")
    for name, _, _ in REQUIRED_SECRETS:
        try:
            exists = sm.has_secret(name)
        except SecretsBackendError as exc:
            print(f"  [ERR] {name}: {exc}")
            return 2
        status = "OK" if exists else "MISSING"
        if not exists:
            missing += 1
        print(f"  [{status}] {name}")
    return 0 if missing == 0 else 1


def interactive_setup(sm: SecretsManager) -> int:
    """Prompt user for secrets and persist them into keyring securely."""
    print("Настройка секретов Smart Voice Notes в системном keyring.")
    print("Вводимые значения не отображаются на экране.\n")

    for name, description, can_generate in REQUIRED_SECRETS:
        already_set = sm.has_secret(name)
        hint = "уже задан, Enter — оставить прежний" if already_set else "обязательно"
        if can_generate and not already_set:
            hint = "Enter — сгенерировать случайный 256-бит ключ"

        value = getpass.getpass(f"{name} ({description}) [{hint}]: ").strip()
        if not value:
            if already_set:
                print(f"  -> {name}: оставлено текущее значение.")
                continue
            if can_generate:
                value = (
                    CryptoService.generate_master_key()
                    if name == "ENCRYPTION_MASTER_KEY"
                    else secrets.token_urlsafe(32)
                )
                sm.set_secret(name, value)
                print(f"  -> {name}: сгенерирован и сохранен в keyring.")
                continue
            print(f"  -> Пропущено: {name} не задан.")
            continue

        if name == "ENCRYPTION_MASTER_KEY":
            # Validate key format before saving
            CryptoService(value)

        sm.set_secret(name, value)
        print(f"  -> {name}: сохранен в keyring.")

    print("\nГотово. Проверьте состояние командой: python setup_secrets.py --check")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Управление секретами в keyring")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Проверить наличие всех секретов без вывода значений",
    )
    parser.add_argument(
        "--backend",
        default="keyring",
        help="Backend секретов (по умолчанию: keyring)",
    )
    args = parser.parse_args(argv)

    sm = SecretsManager(backend_mode=args.backend)
    if args.check:
        return check_secrets(sm)
    return interactive_setup(sm)


if __name__ == "__main__":
    sys.exit(main())
