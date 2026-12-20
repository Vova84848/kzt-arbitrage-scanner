FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HEADLESS=1 \
    USE_API_ANYTHING=0 \
    REFERENCE_RATE_MODE=auto \
    REQUIRE_POSITIVE_FIXED_EDGE=1 \
    NOTIFY_ON_STARTUP=1

WORKDIR /app

COPY requirements-bot.txt .
RUN pip install --no-cache-dir -r requirements-bot.txt

COPY . .

CMD ["python", "bot_run.py"]
