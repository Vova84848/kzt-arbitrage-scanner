#!/usr/bin/env python3
"""Small helper to find the chat ID for the scanner's Telegram bot."""
import json
import os
import sys
import requests

try:
    from dotenv import load_dotenv
except ModuleNotFoundError:
    print("[!] python-dotenv не установлен. Устанавливаю автоматически...")
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "python-dotenv>=1.0.1"])
    from dotenv import load_dotenv

load_dotenv()
token = os.getenv("TELEGRAM_TOKEN", "").strip()
if not token:
    token = input("Вставь токен бота от @BotFather: ").strip()
if not token:
    raise SystemExit("Токен не указан.")

base = f"https://api.telegram.org/bot{token}"
print("1) Открой своего бота в Telegram и нажми Start / отправь /start.")
print("2) Если это группа/канал — добавь туда бота (для канала обычно нужен админ).")
input("3) После этого нажми Enter здесь... ")

r = requests.get(f"{base}/getUpdates", timeout=15)
r.raise_for_status()
data = r.json()
if not data.get("ok"):
    raise SystemExit("Telegram API вернул ошибку: " + str(data))

seen = {}
for upd in data.get("result", []):
    msg = upd.get("message") or upd.get("channel_post") or upd.get("edited_message")
    if not msg:
        continue
    chat = msg.get("chat", {})
    cid = chat.get("id")
    if cid is not None:
        seen[str(cid)] = {
            "id": cid,
            "type": chat.get("type"),
            "title": chat.get("title") or chat.get("username") or chat.get("first_name") or "—",
        }

if not seen:
    print("Не нашёл сообщений. Убедись, что ты написал /start боту, затем запусти скрипт ещё раз.")
    sys.exit(1)

print("\nНайденные чаты:")
for item in seen.values():
    print(f"  ID: {item['id']} | type: {item['type']} | {item['title']}")

print("\nСкопируй нужный ID в .env как TELEGRAM_CHAT_ID=...")
