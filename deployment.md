# Smart Voice Notes: Deployment Guide (Ubuntu Desktop / Server)

Сервис создания зашифрованных голосовых заметок из Telegram с локальным распознаванием речи (`faster-whisper`), LLM-обработкой (`gemma4:e2b` через Ollama) и облачным хранением в Supabase.

---

## 1. Системные требования

- **ОС:** Ubuntu 22.04 / 24.04+ (Desktop или Server)
- **ОЗУ:** от 16 GB DDR5
- **GPU (рекомендуемо):** NVIDIA от 6 GB VRAM (например, RTX 3050 6GB) — `gemma4:e2b` работает на GPU, а `faster-whisper` (`small`, `int8`) на CPU (i5-12450H), не конкурируя за видеопамять
- **Зависимости ОС:** `ffmpeg`, `ollama`, Python 3.12 (рекомендуется для готовых колес `faster-whisper`) или Python 3.10+ с build-инструментами

```bash
sudo apt update
sudo apt install -y ffmpeg python3-venv python3-dev build-essential libavcodec-dev libavformat-dev libavdevice-dev pkg-config
```

---

## 2. Подготовка Ollama и модели Gemma 4

Установите Ollama и загрузите модель:

```bash
ollama pull gemma4:e2b
```

Опционально (для улучшенного векторного поиска в RAG; без неё используется встроенный оффлайн-эмбеддер):

```bash
ollama pull bge-m3
```

---

## 3. Подготовка Supabase

1. Откройте **SQL Editor** в панели Supabase и выполните скрипт из [`schema.sql`](schema.sql) для чистой установки. Если таблица `notes` уже существует в старой незашифрованной схеме — выполните [`migrations/001_encrypted_notes_schema.sql`](migrations/001_encrypted_notes_schema.sql): он переименует старую таблицу и создаст актуальную (идемпотентно).
2. Создайте **ПРИВАТНЫЙ** (Public = OFF!) Storage bucket с именем `voice-notes` (миграция делает это автоматически).
3. В настройках API скопируйте `Project URL` и `service_role` ключ (так как в `schema.sql` включен RLS, серверный бот и Streamlit работают с ним; никогда не передавайте `service_role` во внешний фронтенд).
   - Если вы используете `publishable`/`anon` ключ, миграция создаёт разрешающие RLS-политики `svn_*_anon_all`. Это подходит для личного проекта, но для продакшена лучше перейти на `service_role`.
4. После миграции перезапустите бота и Streamlit — при старте они проверяют наличие `*_enc`-колонок и пишут понятную ошибку, если схема не обновлена.

---

## 4. Безопасная настройка секретов (`keyring` / Docker Secrets)

### Вариант А — Локальный запуск на Ubuntu Desktop (через `keyring`)

```bash
cd voice_bot
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

python setup_secrets.py
python setup_secrets.py --check
```

Скрипт сохранит `BOT_TOKEN`, `SUPABASE_URL`, `SUPABASE_KEY`, а также автоматически сгенерирует 256-битный `ENCRYPTION_MASTER_KEY` и `WEBAPP_TOKEN_SECRET` в системное хранилище Ubuntu (`SecretService` / `gnome-keyring`) без записи открытых `.env`-файлов.

### Вариант Б — Продакшен / «в массы» на Ubuntu Server (Docker Secrets)

На headless-сервере без GUI `gnome-keyring` недоступен. Используйте `docker-compose.yml`:
1. Создайте директорию `voice_bot/secrets/` с правами `chmod 700 secrets` и разместите в ней файлы:
   - `bot_token`, `supabase_url`, `supabase_key`, `encryption_master_key`, `webapp_token_secret` (каждый `chmod 600`).
2. Запустите стек:

```bash
docker compose up -d --build
```

*(Либо используйте `systemd` с директивой `LoadCredential=` и `SECRETS_BACKEND=systemd`.)*

---

## 5. Запуск локально

Терминал 1 (бот):
```bash
cd voice_bot
source venv/bin/activate
python bot.py
```

Терминал 2 (веб-интерфейс):
```bash
cd voice_bot
source venv/bin/activate
streamlit run webapp.py
```

### Основные переменные окружения (не секретные)

- `ALLOWED_USER_IDS` — список Telegram ID через запятую (если пусто — открытый режим «в массы» с rate-limit; для приватного режима укажите свой ID).
- `RATE_LIMIT_MAX_REQUESTS` / `RATE_LIMIT_WINDOW_SEC` — лимит запросов на пользователя (по умолчанию `10` за `60` сек).
- `LLM_MODEL` — модель Ollama (по умолчанию `gemma4:e2b`, можно переключить на `gemma4:e4b`).
- `WHISPER_MODEL` / `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` — по умолчанию `small` / `cpu` / `int8`.
- `WEBAPP_URL` — публичный HTTPS-адрес вашего Streamlit при деплое (по умолчанию `http://localhost:8501`).
- `WEBAPP_TOKEN_TTL_SEC` — срок жизни ссылки из `/link` (по умолчанию `86400` секунд).
- `ALLOW_INSECURE_DEV_LOGIN=1` — включает dev-вход по Telegram User ID (только для локальной отладки).

---

## 6. Проверка тестами

```bash
python3 -m unittest discover -s voice_bot/tests -v
```

---

## 7. Диагностика частых проблем

Быстрая проверка окружения:

```bash
python doctor.py
```

### Бот отвечает ошибкой на голосовое сообщение
- В логах `TypeError: open() got an unexpected keyword argument 'metadata_errors'` — несовместимость `faster-whisper` с новыми версиями PyAV. Проект уже обходит её: WAV после `ffmpeg` читается через `wave`/`numpy` и передаётся в `transcribe` как массив. Убедитесь, что используется актуальный `stt_service.py` и установлен `numpy`.
- `Could not find the 'cleaned_text_enc' column` — не выполнена миграция Supabase (см. п. 3).
- `Утилита 'ffmpeg' не найдена` — установите `ffmpeg`.

### В веб-интерфейс не пускает
- `Bad Request: inline keyboard button URL 'http://localhost...' is invalid: Wrong HTTP URL` — Telegram не принимает localhost/private IP в URL-кнопках. Запустите `./tunnel.sh` (публичный адрес сохранится в `.webapp_url`).
- Бесплатный туннель pinggy действует 60 минут. По истечении запустите `./tunnel.sh` ещё раз — бот подхватит новый адрес автоматически; либо задайте постоянный публичный HTTPS-адрес в `WEBAPP_URL`.
- `TelegramConflictError: terminated by other getUpdates request` или `/link` присылает старый нерабочий адрес — запущено несколько ботов одновременно. Оставьте один процесс: `pkill -f "python bot.py"`, затем `./run_bot.sh`. Актуальная версия бота сама блокирует второй запуск (lock-файл в `/tmp`).
- `/link` всегда присылает токен текстом, даже если URL публичный: его можно вставить в боковой панели, если кнопка не открывается. Бот также проверяет доступность публичного адреса и предупреждает, если туннель не отвечает.
- Ссылка из `/link` живёт `WEBAPP_TOKEN_TTL_SEC` и подписана `WEBAPP_TOKEN_SECRET`. Запросите новую командой `/link`.
- После успешного входа токен остаётся в URL, поэтому перезагрузка страницы не требует повторной авторизации. Кнопка «Выйти» очищает его.
- Если Streamlit запущен на другой машине/порту, укажите корректный `WEBAPP_URL` (например, `https://notes.example.com`) и перезапустите бота.
- Для локальной отладки: `ALLOW_INSECURE_DEV_LOGIN=1 streamlit run webapp.py`.

### Ollama недоступна из Docker
В `docker-compose.yml` оба сервиса (`bot` и `webapp`) должны иметь `OLLAMA_HOST=http://host.docker.internal:11434` и `extra_hosts: host.docker.internal:host-gateway` (уже настроено).
