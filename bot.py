import asyncio
import hashlib
import json
import logging
import os
import random
import re
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("newsbot")

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
TARGET = os.environ["TARGET"]  # ваш канал: @mychannel или числовой id
SOURCES = [s.strip() for s in os.environ["SOURCES"].split(",") if s.strip()]
# Приписка в конце каждого поста (разметка Telegram markdown: [текст](ссылка), **жирный**)
FOOTER = os.getenv("FOOTER", "").replace("\\n", "\n")

# Посты с этими словами пропускаем (реклама и т.п.)
STOP_WORDS = ["#реклама", "реклама.", "erid", "промокод", "розыгрыш", "на правах рекламы"]

# Что вырезать из текста источника (их подписи, призывы подписаться и т.д.)
REMOVE_PATTERNS = [
    r"(?im)^.*подписа(ться|йтесь|йся).*$",
    r"(?im)^.*прислать новость.*$",
    r"(?im)^.*предложить новость.*$",
]

# Фильтр по теме (запасной, когда Groq выключен или недоступен).
# Пустое значение KEYWORDS = фильтр выключен.
KEYWORDS = [
    k.strip().lower()
    for k in os.getenv("KEYWORDS", "йошкар,марий,марийск,медведево,оршанк").split(",")
    if k.strip()
]

# --- Groq (необязательно) ---
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
REWRITE = os.getenv("REWRITE", "1").strip() not in ("0", "false", "False", "")
groq_client = None
if GROQ_API_KEY:
    from groq import AsyncGroq

    groq_client = AsyncGroq(api_key=GROQ_API_KEY)

SYSTEM_PROMPT = """Ты редактор городского новостного канала Йошкар-Олы (республика Марий Эл).
Тебе дают текст поста из чужого канала. Верни ТОЛЬКО JSON такого вида:
{"relevant": true/false, "ad": true/false, "text": "..."}

relevant: true, если пост — реальная новость или полезная информация для жителей Йошкар-Олы,
Марий Эл и ближайших районов. false — если пост про другой регион, это общая федеральная
новость без связи с регионом, мем, опрос, конкурс или пустая болтовня.
ad: true, если это реклама, платная публикация, продвижение товара/услуги/канала/бота.
text: """ + (
    "новость, переписанная своими словами: коротко, нейтрально, по-русски. Строго сохрани все факты, "
    "имена, числа, даты, время и адреса. Ничего не добавляй и не выдумывай. Убери призывы подписаться, "
    "ссылки на другие каналы и подписи источника. Без Markdown и эмодзи-рекламы."
    if REWRITE
    else "пустая строка."
)


SEEN_FILE = Path(os.getenv("SEEN_FILE", "seen.json"))
SESSION_STRING = os.getenv("SESSION_STRING")
client = TelegramClient(
    StringSession(SESSION_STRING) if SESSION_STRING else "session", API_ID, API_HASH
)
lock = asyncio.Lock()


def load_seen() -> list:
    if SEEN_FILE.exists():
        try:
            return json.loads(SEEN_FILE.read_text())
        except Exception:
            pass
    return []


seen = load_seen()


def save_seen():
    try:
        SEEN_FILE.write_text(json.dumps(seen[-2000:]))
    except Exception:
        log.exception("Не удалось сохранить seen.json")


def clean(text: str) -> str:
    for p in REMOVE_PATTERNS:
        text = re.sub(p, "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def is_ad(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in STOP_WORDS)


def on_topic(text: str) -> bool:
    if not KEYWORDS:
        return True
    low = text.lower()
    return any(k in low for k in KEYWORDS)


def fingerprint(text: str) -> str:
    norm = re.sub(r"\W+", " ", text.lower()).strip()[:150]
    return hashlib.sha1(norm.encode()).hexdigest()


def usable_media(msg) -> bool:
    return isinstance(msg.media, (MessageMediaPhoto, MessageMediaDocument))


def numbers(s: str) -> set:
    return set(re.findall(r"\d+", s))


async def ask_groq(text: str):
    """Возвращает (relevant, ad, new_text) или None, если Groq недоступен/ответ плохой."""
    if not groq_client or not text:
        return None
    try:
        r = await asyncio.wait_for(
            groq_client.chat.completions.create(
                model=GROQ_MODEL,
                temperature=0.2,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": text[:6000]},
                ],
            ),
            timeout=25,
        )
        data = json.loads(r.choices[0].message.content)
        relevant = bool(data.get("relevant", True))
        ad = bool(data.get("ad", False))
        new_text = str(data.get("text") or "").strip()
    except Exception as e:
        log.warning("Groq недоступен (%s), работаю без ИИ", type(e).__name__)
        return None

    if REWRITE and relevant and not ad:
        # защита от галлюцинаций: числа из оригинала не должны пропасть
        if not new_text or not numbers(text) <= numbers(new_text) or len(new_text) > len(text) * 1.5:
            log.warning("Рерайт отклонён проверкой, беру оригинал")
            new_text = text
    else:
        new_text = text
    return relevant, ad, new_text


async def publish(text: str, media: list):
    text = clean(text)
    if is_ad(text):
        log.info("Пропущено: реклама (стоп-слова)")
        return
    if not text and not media:
        return

    orig_text = text
    verdict = await ask_groq(text)
    if verdict is not None:
        relevant, ad, text = verdict
        if ad:
            log.info("Пропущено: реклама (Groq)")
            return
        if not relevant:
            log.info("Пропущено: не по теме (Groq)")
            return
    elif text and not on_topic(text):
        log.info("Пропущено: не про Йошкар-Олу")
        return

    async with lock:
        fp = fingerprint(orig_text) if orig_text else None
        if fp and fp in seen:
            log.info("Пропущено: дубль")
            return

        caption = f"{text}\n\n{FOOTER}".strip()
        try:
            if media:
                if len(caption) <= 1024:
                    await client.send_file(TARGET, media, caption=caption)
                else:
                    await client.send_file(TARGET, media)
                    await client.send_message(TARGET, caption, link_preview=False)
            else:
                await client.send_message(TARGET, caption, link_preview=True)
            if fp:
                seen.append(fp)
                save_seen()
            log.info("Опубликовано (%d симв., медиа: %d)", len(text), len(media))
            await asyncio.sleep(random.uniform(2, 5))
        except FloodWaitError as e:
            log.warning("FloodWait, жду %s сек", e.seconds)
            await asyncio.sleep(e.seconds + 1)
        except Exception:
            log.exception("Ошибка публикации")


@client.on(events.Album(chats=SOURCES))
async def on_album(event):
    text = next((m.text for m in event.messages if m.text), "")
    media = [m.media for m in event.messages if usable_media(m)]
    await publish(text, media)


@client.on(events.NewMessage(chats=SOURCES))
async def on_message(event):
    m = event.message
    if m.grouped_id:  # альбомы обрабатываются отдельно
        return
    await publish(m.text or "", [m.media] if usable_media(m) else [])


async def health_server():
    """Мини HTTP-сервер: нужен, только если запускаете как Web Service на Render."""
    port = os.getenv("PORT")
    if not port:
        return

    async def handle(reader, writer):
        await reader.read(1024)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    await asyncio.start_server(handle, "0.0.0.0", int(port))
    log.info("Health-сервер на порту %s", port)


async def main():
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit(
            "Нет авторизации. Сгенерируйте SESSION_STRING командой: python gen_session.py"
        )
    await health_server()
    log.info(
        "Слушаю: %s -> %s | Groq: %s",
        ", ".join(SOURCES),
        TARGET,
        f"{GROQ_MODEL} (рерайт {'вкл' if REWRITE else 'выкл'})" if groq_client else "выключен",
    )
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
