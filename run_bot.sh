#!/usr/bin/env bash
# Запуск Telegram-бота. Публичный адрес веб-интерфейса бот читает из
# .webapp_url при каждом /link, поэтому перезапуск туннеля не требует
# перезапуска бота. Переменная WEBAPP_URL (если задана) имеет приоритет.
set -euo pipefail
cd "$(dirname "$0")"

exec ./venv/bin/python bot.py
