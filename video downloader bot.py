"""
Telegram-бот для скачивания видео с YouTube и TikTok.

Зависимости:
    pip install python-telegram-bot yt-dlp

Также нужен установленный ffmpeg (для объединения видео+аудио):
    - Ubuntu/Debian: sudo apt install ffmpeg
    - Mac: brew install ffmpeg
    - Windows: скачать с https://ffmpeg.org/download.html

СНЯТИЕ ЛИМИТА В 50 МБ:
    Стандартный облачный Bot API Telegram ограничивает отправку файлов
    50 МБ. Чтобы поднять лимит до 2 ГБ, нужно запустить локальный
    Bot API сервер (https://github.com/tdlib/telegram-bot-api) и
    указать его адрес через переменную BOT_API_URL, например:

        export BOT_API_URL="http://localhost:8081/bot"

    Инструкция по запуску локального сервера — в ответе, где был
    сгенерирован этот файл.

Запуск:
    export BOT_TOKEN="ваш_токен_от_BotFather"
    export BOT_API_URL="http://localhost:8081/bot"   # опционально, без лимита 50 МБ
    python video_downloader_bot.py
"""

import os
import re
import logging
import asyncio
import tempfile
from pathlib import Path

import yt_dlp
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN")

# Если задан BOT_API_URL — используем локальный Bot API сервер (лимит файла 2 ГБ).
# Если не задан — используем облачный API Telegram (лимит файла 50 МБ).
BOT_API_URL = os.environ.get("BOT_API_URL")  # напр. "http://localhost:8081/bot"

# 2000 МБ — лимит локального сервера, 50 МБ — лимит облачного
MAX_FILE_SIZE_MB = 2000 if BOT_API_URL else 50

URL_PATTERN = re.compile(
    r"(https?://)?(www\.)?"
    r"(youtube\.com|youtu\.be|tiktok\.com|vm\.tiktok\.com|vt\.tiktok\.com)"
    r"/\S+",
    re.IGNORECASE,
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Привет! Пришли мне ссылку на видео с YouTube или TikTok, "
        "и я скачаю его и пришлю тебе файлом.\n\n"
        f"Ограничение: файлы до {MAX_FILE_SIZE_MB} МБ."
    )


def find_url(text: str) -> str | None:
    match = URL_PATTERN.search(text)
    return match.group(0) if match else None


def download_video(url: str, out_dir: str) -> Path:
    """Скачивает видео через yt-dlp и возвращает путь к файлу."""
    ydl_opts = {
        "outtmpl": os.path.join(out_dir, "%(title).80s.%(ext)s"),
        "format": (
            f"best[filesize<{MAX_FILE_SIZE_MB}M]/"
            "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
        ),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        # если объединялось в mp4, расширение могло измениться
        path = Path(filename)
        if not path.exists():
            mp4_path = path.with_suffix(".mp4")
            if mp4_path.exists():
                path = mp4_path
        return path


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.message.text or ""
    url = find_url(text)

    if not url:
        await update.message.reply_text(
            "Не вижу ссылку на YouTube или TikTok. Пришли, пожалуйста, корректную ссылку."
        )
        return

    status_msg = await update.message.reply_text("⏳ Скачиваю видео...")
    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id, action=ChatAction.UPLOAD_VIDEO
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            loop = asyncio.get_running_loop()
            video_path = await loop.run_in_executor(
                None, download_video, url, tmp_dir
            )
        except yt_dlp.utils.DownloadError as e:
            logger.error("Ошибка скачивания: %s", e)
            await status_msg.edit_text(
                "❌ Не удалось скачать видео. Возможно, ссылка недействительна, "
                "видео приватное или платформа заблокировала запрос."
            )
            return
        except Exception as e:
            logger.exception("Неожиданная ошибка")
            await status_msg.edit_text(f"❌ Произошла ошибка: {e}")
            return

        if not video_path.exists():
            await status_msg.edit_text("❌ Файл не найден после скачивания.")
            return

        size_mb = video_path.stat().st_size / (1024 * 1024)
        if size_mb > MAX_FILE_SIZE_MB:
            await status_msg.edit_text(
                f"❌ Видео слишком большое ({size_mb:.1f} МБ). "
                f"Лимит бота — {MAX_FILE_SIZE_MB} МБ."
            )
            return

        await status_msg.edit_text("📤 Отправляю файл...")
        try:
            with open(video_path, "rb") as f:
                await update.message.reply_video(
                    video=f,
                    caption=video_path.stem,
                    supports_streaming=True,
                    read_timeout=120,
                    write_timeout=120,
                    connect_timeout=60,
                )
            await status_msg.delete()
        except Exception as e:
            logger.exception("Ошибка отправки")
            await status_msg.edit_text(f"❌ Не удалось отправить файл: {e}")


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit(
            "Не задан BOT_TOKEN. Установите переменную окружения BOT_TOKEN "
            "с токеном, полученным от @BotFather."
        )

    builder = Application.builder().token(BOT_TOKEN)
    if BOT_API_URL:
        builder = builder.base_url(f"{BOT_API_URL.rstrip('/')}/").local_mode(True)
        logger.info("Используется локальный Bot API сервер: %s", BOT_API_URL)
    app = builder.build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("Бот запущен")
    app.run_polling()


if __name__ == "__main__":
    main()
