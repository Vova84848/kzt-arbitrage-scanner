# Деплой на бесплатный 24/7 бот-хостинг (без банковской карты)

Проект подготовлен для лёгкого запуска 24/7 в контейнере **128–256 МБ RAM** (потребляет ~45–60 МБ RAM, без Node.js и браузера).

## Подходящие бесплатные площадки без карты
- **Kerit Cloud** (`kerit.cloud`) — 256 МБ RAM, Python, 24/7, бесплатное продление раз в 7 дней.
- **Bot-Hosting.net** (`bot-hosting.net`) — панель Pterodactyl под Python-ботов, 24/7.
- **Lunafy** (`lunafy.run`) — 256 МБ RAM, Python, 24/7, бесплатное продление раз в 7 дней.
- **FPS.ms** (`fps.ms`) — бесплатный контейнер `c.pico` (128 МБ RAM) / Docker.

---

## Шаг 1. Получи токен и `chat_id` Telegram
1. В Telegram напиши **@BotFather** → `/newbot` → скопируй `TELEGRAM_TOKEN`.
2. Открой своего нового бота и нажми **Start** (`/start`).
3. Узнай свой `TELEGRAM_CHAT_ID` — запусти локально `telegram_setup.bat` (или напиши боту `@userinfobot`).

---

## Шаг 2. Загрузи файлы на хостинг
В панели хостинга создай **Python 3.11 / 3.12 / 3.13** сервер и загрузи файлы проекта (архивом или через Git):
- Папки: `core/`, `sources/`, `utils/`
- Файлы: `bot_run.py`, `main.py`, `config.py`, `models.py`, `requirements-bot.txt`

> **Важно:** если хостинг автоматически устанавливает пакеты из `requirements.txt`, просто переименуй `requirements-bot.txt` → `requirements.txt` на сервере (чтобы не пытался ставить `api-anything`, который требует Node.js).

---

## Шаг 3. Настрой запуск в панели (Startup / Environment)
1. **Main / Startup file**: `bot_run.py`
2. **Requirements file** (если есть поле): `requirements-bot.txt`
3. **Environment Variables** (или создай `.env` в корне сервера):
   ```env
   TELEGRAM_TOKEN=твой_токен_от_BotFather
   TELEGRAM_CHAT_ID=твой_chat_id
   ```
   Опционально — чтобы приходили **только жирные аномалии (супер-плюс)**:
   ```env
   REQUIRE_POSITIVE_FIXED_EDGE=1
   MIN_ROI_PERCENT=10
   MIN_PROFIT_RUB=150
   SCAN_INTERVAL=300
   ```
   - `REQUIRE_POSITIVE_FIXED_EDGE=1` уже включён по умолчанию в `bot_run.py` — отсекает лоты дороже живого курса FX.
   - Увеличь `MIN_ROI_PERCENT` (например, `10` или `15`) и `MIN_PROFIT_RUB` (`150`–`300`), если хочешь получать только редкие «супер-плюсы».

---

## Шаг 4. Нажми Start
Сразу после запуска бот:
1. Получит актуальный курс KZT/RUB из интернета.
2. Пришлёт в Telegram сообщение **«✅ KZT Arbitrage Scanner запущен 24/7»**.
3. Начнёт сканировать площадки каждые 5 минут, перепроверять реальное существование найденных лотов и слать аномалии в Telegram.

## Если хостинг поддерживает Docker
Просто задеплой этот репозиторий с готовым `Dockerfile` и передай переменные `TELEGRAM_TOKEN` и `TELEGRAM_CHAT_ID`.
