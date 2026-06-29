import hashlib
import asyncio
import contextlib
import html
import json
import logging
import re
from pathlib import Path

import feedparser
import requests
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import Message

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
STORAGE_PATH = BASE_DIR / "storage.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(BASE_DIR / "news_bot.log", encoding="utf-8"),
        logging.StreamHandler()
    ],
    force=True
)
logger = logging.getLogger(__name__)


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_storage():
    if not STORAGE_PATH.exists():
        data = {"sent_ids": []}
        with open(STORAGE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return data

    with open(STORAGE_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    if "sent_ids" not in data:
        data["sent_ids"] = []
    return data


def save_storage(data):
    with open(STORAGE_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_unique_id(item: dict) -> str:
    raw = item.get("id") or item.get("link") or (item.get("title", "") + item.get("summary", ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

config = load_config()
storage = load_storage()

bot = Bot(
    token=config["bot_token"],
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
dp = Dispatcher()


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.escape(" ".join(text.split()))


def parse_rss(url: str):
    feed = feedparser.parse(url)
    news = []

    for entry in feed.entries[:10]:
        news.append({
            "id": getattr(entry, "id", None),
            "title": getattr(entry, "title", "Без названия"),
            "link": getattr(entry, "link", ""),
            "summary": getattr(entry, "summary", ""),
            "published": getattr(entry, "published", "")
        })

    return news

def extract_image_from_rss_entry(entry) -> str | None:
    media_content = getattr(entry, "media_content", None)
    if media_content and isinstance(media_content, list) and len(media_content) > 0:
        url = media_content[0].get("url")
        if url:
            return url

    enclosures = getattr(entry, "enclosures", None)
    if enclosures and isinstance(enclosures, list) and len(enclosures) > 0:
        url = enclosures[0].get("url")
        if url:
            return url

    return None


def extract_image_from_page(url: str) -> str | None:
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        meta = soup.select_one('meta[property="og:image"]')
        if meta and meta.get("content"):
            return meta["content"]

        meta = soup.select_one('meta[name="twitter:image"]')
        if meta and meta.get("content"):
            return meta["content"]

    except Exception as e:
        logger.error("Ошибка поиска картинки: %s", e)

    return None


def get_news_image(item: dict) -> str | None:
    temp_entry = type("Entry", (), item)
    image_url = extract_image_from_rss_entry(temp_entry)
    if image_url:
        return image_url

    return extract_image_from_page(item.get("link", ""))


def format_caption(item: dict) -> str:
    title = strip_html(item.get("title", "Без названия"))
    summary = strip_html(item.get("summary", ""))
    link = item.get("link", "")
    published = strip_html(item.get("published", ""))

    base = f"📰 <b>{title}</b>\n"
    if published:
        base += f"🕒 {published}\n"
    base += f"\n🔗 <a href=\"{link}\">Открыть новость</a>"

    max_caption_len = 1024
    reserved = len(base) + 2
    max_summary_len = max(0, max_caption_len - reserved)

    if summary:
        summary = summary[:max_summary_len]
        text = f"📰 <b>{title}</b>\n"
        if published:
            text += f"🕒 {published}\n"
        text += f"\n{summary}\n"
        text += f"🔗 <a href=\"{link}\">Открыть новость</a>"
        return text

    return base


async def send_news_item(item: dict):
    image_url = get_news_image(item)
    caption = format_caption(item)

    if image_url:
        await bot.send_photo(
            chat_id=config["chat_id"],
            photo=image_url,
            caption=caption[:1024],
            parse_mode=ParseMode.HTML
        )
    else:
        await bot.send_message(
            chat_id=config["chat_id"],
            text=caption,
            disable_web_page_preview=False
        )


async def send_new_news():
    news_list = parse_rss(config["rss_url"])

    if not news_list:
        logger.info("Новостей в RSS не найдено")
        return

    sent_ids = set(storage.get("sent_ids", []))
    new_items = []

    for item in reversed(news_list):
        unique_id = get_unique_id(item)
        if unique_id not in sent_ids:
            new_items.append(item)

    for item in new_items:
        try:
            await send_news_item(item)

            unique_id = get_unique_id(item)
            sent_ids.add(unique_id)
            storage["sent_ids"] = list(sent_ids)[-1000:]
            save_storage(storage)

            logger.info("Отправлена новость: %s | uid=%s", strip_html(item["title"]), unique_id[:12])
            await asyncio.sleep(1)

        except Exception as e:
            logger.error("Ошибка отправки новости: %s", e)


async def news_checker():
    while True:
        try:
            logger.info("Проверка RSS...")
            await send_new_news()
        except Exception as e:
            logger.error("Ошибка в news_checker: %s", e)

        await asyncio.sleep(config.get("check_interval", 300))


@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я бот новостей с игрового сайта.\n"
        "Команда /news — проверить новости вручную."
    )


@dp.message(Command("news"))
async def cmd_news(message: Message):
    await message.answer("Проверяю новости...")
    await send_new_news()
    await message.answer("Готово.")


async def main():
    await bot.delete_webhook(drop_pending_updates=True)
    checker_task = asyncio.create_task(news_checker())

    try:
        await dp.start_polling(bot)
    finally:
        checker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await checker_task
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())