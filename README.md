# 🎙 Smart Voice Notes

Информационная система для автоматической транскрибации, интеллектуального структурирования и защищённого хранения голосовых сообщений, аудиофайлов и видеозаметок из Telegram с локальным выполнением моделей ИИ и клиентским шифрованием.

---

## 👤 Автор

- **ФИО:** Телеш Александр Сергеевич
- **Специальность:** Искусственный интеллект
- **Группа:** СДП-ИИ-231
- **GitHub:** [@teleshas23](https://github.com/teleshas23)

---

## 📖 Краткое описание проекта

**Smart Voice Notes** объединяет Telegram-бота и веб-дашборд в единый защищённый контур обработки персональных аудиозаметок:

1. **Локальное распознавание речи (STT):** аудиопоток из Telegram (`.ogg`, `.mp3`, `.wav`, `.mp4`) нормализуется через `ffmpeg` (16 кГц моно PCM WAV), считывается напрямую в `float32`-массив `numpy` (в обход несовместимости PyAV) и транскрибируется на CPU локальной моделью `faster-whisper` (`small`, `int8`, с фильтрацией тишины Silero VAD).
2. **Интеллектуальное структурирование (LLM):** сырой транскрипт обрабатывается локальной языковой моделью `gemma4:e2b` через `Ollama` на GPU со строгой JSON-схемой вывода (заголовок, очищенный текст, краткая выжимка, теги) и схемой Map-Reduce для длинных записей. Поддерживаются 4 режима (команда `/mode`):
   - `note` — структурированная заметка;
   - `todo` — список задач и договорённостей;
   - `summary` — компактный конспект;
   - `post` — готовый текст сообщения или поста.
3. **Клиентское шифрование (AES-256-GCM + HKDF-SHA256):** все текстовые поля заметки шифруются на стороне клиента перед записью в PostgreSQL (Supabase), а исходные аудиофайлы шифруются в бинарный формат `SVN1` и загружаются в приватный Storage bucket `voice-notes`. Ключи изолируются для каждого `user_id` через HKDF-SHA256, а секреты хранятся в системном `keyring` (или `Docker Secrets`).
4. **Локальный семантический поиск (RAG):** команда `/ask <вопрос>` (или обычное сообщение в чате) ищет релевантные заметки в локальной базе SQLite (`rag_index.sqlite3`), где хранятся только числовые векторы и SHA-256 хэши без открытого текста (`bge-m3` через Ollama с автоматическим резервом на оффлайн-эмбеддер `HashedNgramEmbedder`).
5. **Веб-дашборд (Streamlit):** вход по безсессионным подписанным токенам **HMAC-SHA256** (команда `/link`), полнотекстовый поиск, фильтрация по тегам, дате и избранному, расшифровка и прослушивание аудио в памяти, редактирование и экспорт в Markdown/JSON.

### Скриншоты работы
> Поместите изображения в каталог `docs/screenshots/` и раскомментируйте блок ниже:
> - `docs/screenshots/telegram_bot.png` — работа Telegram-бота (`/start`, `/mode`, карточка заметки, `/ask`, `/link`)
> - `docs/screenshots/streamlit_dashboard.png` — веб-интерфейс Streamlit (поиск, фильтры, карточка с аудиоплеером)
> - `docs/screenshots/supabase_encrypted.png` — зашифрованные записи `*_enc` и приватный bucket `voice-notes` в Supabase

<!--
![Telegram-бот](docs/screenshots/telegram_bot.png)
![Веб-дашборд Streamlit](docs/screenshots/streamlit_dashboard.png)
![Зашифрованное хранилище Supabase](docs/screenshots/supabase_encrypted.png)
-->

---

## 🛠 Требования

- **ОС:** Linux (проверено на Ubuntu 26.04.1 LTS)
- **Python:** 3.10+ (проверено на Python 3.14.4)
- **Системные утилиты:** `ffmpeg`, `git`, `ssh` (для `./tunnel.sh`)
- **Локальный сервер LLM:** [Ollama](https://ollama.com/) с моделью `gemma4:e2b` (опционально `bge-m3` для нейросетевых эмбеддингов RAG)
- **Облачное хранилище:** проект в [Supabase](https://supabase.com/) (PostgreSQL + Storage)
- **Аппаратно (рекомендуемо):** от 16 ГБ ОЗУ и GPU NVIDIA от 6 ГБ VRAM (Whisper работает на CPU, Gemma 4 — на GPU)

---

## 🚀 Как запустить

### 1. Клонирование репозитория и установка зависимостей

```bash
git clone https://github.com/teleshas23/smart-voice-notes.git
cd smart-voice-notes/voice_bot

sudo apt update && sudo apt install -y ffmpeg python3-venv

python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Загрузка локальной модели LLM в Ollama

```bash
ollama pull gemma4:e2b
# Опционально для улучшенного векторного поиска (без неё используется встроенный HashedNgramEmbedder):
# ollama pull bge-m3
```

### 3. Подготовка базы данных Supabase

Откройте **SQL Editor** в панели Supabase и выполните миграционный скрипт:
- `voice_bot/migrations/001_encrypted_notes_schema.sql` (безопасная миграция с сохранением старой таблицы при её наличии)
- или `voice_bot/schema.sql` (для чистой установки).

### 4. Настройка секретов и диагностика окружения

Секреты сохраняются в системный `keyring` (без открытых `.env`-файлов):

```bash
python setup_secrets.py
```

При настройке укажите:
- `BOT_TOKEN` — токен бота от `@BotFather`;
- `SUPABASE_URL` — URL вашего проекта Supabase;
- `SUPABASE_KEY` — ключ Supabase (`anon`/`publishable` или `service_role`);
- `ENCRYPTION_MASTER_KEY` — нажмите `Enter` для автоматической генерации 256-битного ключа;
- `WEBAPP_TOKEN_SECRET` — нажмите `Enter` для автоматической генерации секрета подписи HMAC-SHA256.

Проверьте готовность системы:

```bash
python setup_secrets.py --check
python doctor.py
```

### 5. Запуск сервисов

Откройте три терминала в каталоге `smart-voice-notes/voice_bot`:

**Терминал 1 — веб-дашборд Streamlit (порт `8501`):**
```bash
./run_webapp.sh
```

**Терминал 2 — публичный HTTPS-туннель (чтобы кнопки веб-доступа открывались прямо из Telegram):**
```bash
./tunnel.sh
```
*(Публичный адрес автоматически сохраняется в `.webapp_url`, бот считывает его без перезапуска.)*

**Терминал 3 — Telegram-бот:**
```bash
./run_bot.sh
```

### 6. Проверка тестами

```bash
./venv/bin/pytest -v
# или через стандартный unittest:
# ./venv/bin/python -m unittest discover -s tests -v
```
