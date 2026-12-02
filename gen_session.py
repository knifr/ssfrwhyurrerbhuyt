"""Запустите ОДИН РАЗ на своём компьютере, чтобы получить SESSION_STRING для Render."""
import os

from dotenv import load_dotenv
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

load_dotenv()
api_id = int(os.getenv("API_ID") or input("API_ID: "))
api_hash = os.getenv("API_HASH") or input("API_HASH: ")

with TelegramClient(StringSession(), api_id, api_hash) as c:
    print("\nВАШ SESSION_STRING (держите в секрете, это доступ к аккаунту):\n")
    print(c.session.save())
