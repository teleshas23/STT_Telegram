#!/usr/bin/env bash
# Поднимает публичный HTTPS-туннель к локальному Streamlit (порт 8501)
# и записывает адрес в .webapp_url, откуда его читает config.py.
#
# Использование:
#   ./tunnel.sh              # поднять туннель
#   ./tunnel.sh --stop       # остановить туннель
#
# По умолчанию используется pinggy.io (SSH, без установки и аккаунта).
# Бесплатный туннель живет 60 минут — просто запустите скрипт снова.
# Резервный вариант — cloudflared, если он установлен и доступен.

set -euo pipefail
cd "$(dirname "$0")"

PORT="${WEBAPP_PORT:-8501}"
PID_FILE="${TMPDIR:-/tmp}/smart_voice_notes_tunnel.pid"
LOG_FILE="${TUNNEL_LOG:-${TMPDIR:-/tmp}/smart_voice_notes_tunnel.log}"

if [[ "${1:-}" == "--stop" ]]; then
  if [[ -f "$PID_FILE" ]]; then
    kill "$(cat "$PID_FILE")" 2>/dev/null || true
    rm -f "$PID_FILE"
  fi
  rm -f .webapp_url
  echo "Туннель остановлен."
  exit 0
fi

if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "Туннель уже запущен (PID $(cat "$PID_FILE")). Сначала: ./tunnel.sh --stop"
  exit 1
fi

: > "$LOG_FILE"

start_pinggy() {
  nohup ssh -p 443 -o StrictHostKeyChecking=no -o ServerAliveInterval=30 \
    -o ConnectTimeout=15 -R0:localhost:"$PORT" a.pinggy.io >"$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
}

start_cloudflared() {
  nohup cloudflared tunnel --url "http://localhost:$PORT" --no-autoupdate >"$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
}

wait_for_url() {
  local pattern="$1"
  local url=""
  for _ in $(seq 1 30); do
    url="$(grep -Eo "$pattern" "$LOG_FILE" 2>/dev/null | grep -v 'api\.pinggy\.io' | head -1 || true)"
    [[ -n "$url" ]] && break
    sleep 1
  done
  printf '%s' "$url"
}

URL=""
if command -v ssh >/dev/null 2>&1; then
  start_pinggy
  URL="$(wait_for_url 'https://[a-z0-9.-]+\.(run\.pinggy-free\.link|free\.pinggy\.net|pinggy\.link|pinggy\.online)')"
fi

if [[ -z "$URL" ]] && command -v cloudflared >/dev/null 2>&1; then
  echo "pinggy не дал URL, пробую cloudflared..."
  start_cloudflared
  URL="$(wait_for_url 'https://[a-z0-9-]+\.trycloudflare\.com')"
fi

if [[ -z "$URL" ]]; then
  echo "Не удалось получить публичный URL. Лог: $LOG_FILE"
  exit 1
fi

printf '%s\n' "$URL" > .webapp_url
echo "Публичный адрес: $URL"
echo "Сохранён в .webapp_url."
echo "Бот подхватит новый адрес автоматически при следующем /link (перезапуск не нужен)."
echo "Бесплатный pinggy-туннель действует 60 минут; затем запустите ./tunnel.sh снова."
