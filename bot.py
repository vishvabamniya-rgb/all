# bot.py
# ✅ UX Improved: click pe instant "processing" + progress bar + clear fail messages
# ✅ If file size > 2GB => split into 2 parts and send both (only then)
# Requirements:
#   pip install -U python-telegram-bot==20.7 requests
#
# Env:
#   BOT_TOKEN=xxxxx
#   API_BASE=https://alldownload-api.vercel.app/api/download

import os
import re
import time
import uuid
import json
import tempfile
import requests

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
API_BASE = os.getenv("API_BASE", "https://alldownload-api.vercel.app/api/download").strip()

if not BOT_TOKEN:
    raise SystemExit("❌ BOT_TOKEN missing. Set env BOT_TOKEN first.")

MAX_SIZE = 2 * 1024 * 1024 * 1024  # 2GB
CACHE: dict[str, dict] = {}
URL_RE = re.compile(r"(https?://[^\s]+)", re.IGNORECASE)
QUALITY_ORDER = ["360p", "480p", "720p", "1080p"]


def call_alldownload_api(video_url: str) -> dict:
    r = requests.get(API_BASE, params={"url": video_url}, timeout=40)
    r.raise_for_status()
    text = r.text.strip()
    if "}{" in text:
        text = text.split("}{", 1)[0] + "}"
    return json.loads(text)


def build_quality_keyboard(token_key: str, formats: list[dict]) -> InlineKeyboardMarkup:
    qmap = {}
    for f in formats:
        q = (f.get("quality") or "").strip()
        if q:
            qmap[q] = f

    buttons = []
    for q in QUALITY_ORDER:
        if q in qmap:
            buttons.append([InlineKeyboardButton(q, callback_data=f"dl|{token_key}|{q}")])

    for q in sorted(qmap.keys()):
        if q not in QUALITY_ORDER:
            buttons.append([InlineKeyboardButton(q, callback_data=f"dl|{token_key}|{q}")])

    return InlineKeyboardMarkup(buttons)


def human_mb(num_bytes: int) -> str:
    return f"{num_bytes / 1024 / 1024:.2f} MB"


def sanitize_filename(name: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")
    return (safe[:80] if safe else "video")


def progress_bar(pct: int | None, width: int = 14) -> str:
    if pct is None:
        return "▓" * (width // 2) + "░" * (width - width // 2)
    filled = int(width * pct / 100)
    return "▓" * filled + "░" * (width - filled)


def stream_download(url: str, status_cb=None) -> str:
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = r.headers.get("content-length")
        total = int(total) if total and total.isdigit() else None

        fd, path = tempfile.mkstemp(prefix="alldl_", suffix=".mp4")
        os.close(fd)

        downloaded = 0
        last_update = 0.0

        with open(path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if not chunk:
                    continue
                f.write(chunk)
                downloaded += len(chunk)

                now = time.time()
                if status_cb and (now - last_update) > 0.8:
                    last_update = now
                    pct = int(downloaded * 100 / total) if total else None
                    status_cb(pct, downloaded, total)

        if status_cb:
            status_cb(100 if total else None, downloaded, total)

        return path


def split_file_into_two(path: str) -> tuple[str, str]:
    size = os.path.getsize(path)
    half = size // 2
    part1 = path + ".part1"
    part2 = path + ".part2"

    with open(path, "rb") as f:
        with open(part1, "wb") as p1:
            p1.write(f.read(half))
        with open(part2, "wb") as p2:
            p2.write(f.read())

    return part1, part2


async def safe_edit(q, text: str, **kwargs):
    try:
        await q.edit_message_text(text, **kwargs)
    except Exception:
        # edit fail (same text / message not found) ignore
        pass


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🚀 *All Downloader Bot*\n\n"
        "🔗 Link bhejo (YouTube/Instagram etc)\n"
        "📸 Thumbnail + Quality buttons aayenge\n"
        "✅ Quality select → progress → file send",
        parse_mode=ParseMode.MARKDOWN,
    )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    m = URL_RE.search(text)
    if not m:
        await update.message.reply_text("❌ Link nahi mila. Ek proper URL bhejo.")
        return

    video_url = m.group(1)
    msg = await update.message.reply_text("🔎 Fetching formats...")

    try:
        data = call_alldownload_api(video_url)
    except Exception as e:
        await msg.edit_text(f"❌ API error: {e}")
        return

    if not data.get("status"):
        await msg.edit_text("❌ API returned status=false")
        return

    formats = data.get("formats") or []
    if not formats:
        await msg.edit_text("❌ No formats found.")
        return

    title = (data.get("title") or "Untitled").strip()
    thumb = (data.get("thumbnail") or "").strip()
    platform = data.get("platform") or "unknown"

    token_key = uuid.uuid4().hex[:10]
    CACHE[token_key] = {"video_url": video_url, "data": data, "created": time.time()}

    kb = build_quality_keyboard(token_key, formats)

    caption = f"🎬 *{title}*\n🌐 Platform: `{platform}`\n\n👇 Quality select karo:"

    try:
        if thumb:
            await update.message.reply_photo(
                photo=thumb,
                caption=caption,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb,
            )
            await msg.delete()
        else:
            await msg.edit_text(caption, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)
    except Exception:
        await msg.edit_text(caption, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)


async def on_quality_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query

    # ✅ instant UI feedback (popup)
    try:
        await q.answer("⏳ Processing... Please wait", show_alert=False)
    except Exception:
        pass

    try:
        _, token_key, quality = (q.data or "").split("|", 2)
    except Exception:
        await safe_edit(q, "❌ Invalid button data.")
        return

    item = CACHE.get(token_key)
    if not item:
        await safe_edit(q, "❌ Session expired. Link dubara bhejo.")
        return

    data = item["data"]
    title = (data.get("title") or "video").strip()
    formats = data.get("formats") or []

    picked = next((f for f in formats if (f.get("quality") or "").strip() == quality), None)
    if not picked:
        await safe_edit(q, "❌ Selected quality not available.")
        return

    direct_url = picked.get("url")
    if not direct_url:
        await safe_edit(q, "❌ Selected quality URL missing.")
        return

    # ✅ stage: starting download
    await safe_edit(
        q,
        f"✅ Quality: *{quality}*\n"
        f"⬇️ Download starting...\n"
        f"`{progress_bar(0)}` `0%`",
        parse_mode=ParseMode.MARKDOWN,
    )

    last_msg_time = 0.0
    last_pct = -1

    def status_cb(pct, downloaded, total):
        nonlocal last_msg_time, last_pct
        now = time.time()

        # Avoid spamming edits
        if pct is not None and pct == last_pct:
            return
        if now - last_msg_time < 1.0:
            return

        last_msg_time = now
        if pct is not None:
            last_pct = pct

        if total:
            txt = (
                f"✅ Quality: *{quality}*\n"
                f"⬇️ Downloading...\n"
                f"`{progress_bar(pct)}` `{pct}%`\n"
                f"({human_mb(downloaded)} / {human_mb(total)})"
            )
        else:
            txt = (
                f"✅ Quality: *{quality}*\n"
                f"⬇️ Downloading...\n"
                f"`{progress_bar(None)}`\n"
                f"Downloaded: {human_mb(downloaded)}"
            )

        context.application.create_task(safe_edit(q, txt, parse_mode=ParseMode.MARKDOWN))

    # Download
    try:
        path = stream_download(direct_url, status_cb=status_cb)
    except Exception as e:
        # ✅ clear fail
        await safe_edit(
            q,
            f"❌ *FAILED*\nDownload error:\n`{e}`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    # ✅ stage: upload
    file_size = os.path.getsize(path)
    base_name = sanitize_filename(title)
    filename = f"{base_name}_{quality}.mp4"

    try:
        if file_size <= MAX_SIZE:
            await safe_edit(
                q,
                f"✅ Quality: *{quality}*\n"
                f"📤 Uploading to Telegram...\n"
                f"File: `{human_mb(file_size)}`",
                parse_mode=ParseMode.MARKDOWN,
            )

            # send video first, fallback document
            try:
                with open(path, "rb") as f:
                    await context.bot.send_video(
                        chat_id=q.message.chat_id,
                        video=f,
                        caption=f"✅ *Done*\n*{title}*\nQuality: `{quality}`",
                        parse_mode=ParseMode.MARKDOWN,
                        filename=filename,
                        supports_streaming=True,
                    )
            except Exception as e_video:
                with open(path, "rb") as f:
                    await context.bot.send_document(
                        chat_id=q.message.chat_id,
                        document=f,
                        caption=f"✅ *Done*\n*{title}*\nQuality: `{quality}`",
                        parse_mode=ParseMode.MARKDOWN,
                        filename=filename,
                    )

            await safe_edit(q, "✅ Sent on Telegram.", parse_mode=ParseMode.MARKDOWN)

        else:
            # split only if >2GB
            await safe_edit(
                q,
                f"⚠️ File *2GB se bada* hai (`{human_mb(file_size)}`)\n"
                f"📦 Splitting into *2 parts*...",
                parse_mode=ParseMode.MARKDOWN,
            )

            part1, part2 = split_file_into_two(path)

            await context.bot.send_message(q.message.chat_id, "⬆️ Uploading Part 1...")
            with open(part1, "rb") as f1:
                await context.bot.send_document(
                    chat_id=q.message.chat_id,
                    document=f1,
                    caption=f"📦 *Part 1*\n*{title}*\nQuality: `{quality}`",
                    parse_mode=ParseMode.MARKDOWN,
                    filename=f"{base_name}_{quality}_part1.bin",
                )

            await context.bot.send_message(q.message.chat_id, "⬆️ Uploading Part 2...")
            with open(part2, "rb") as f2:
                await context.bot.send_document(
                    chat_id=q.message.chat_id,
                    document=f2,
                    caption=f"📦 *Part 2*\n*{title}*\nQuality: `{quality}`",
                    parse_mode=ParseMode.MARKDOWN,
                    filename=f"{base_name}_{quality}_part2.bin",
                )

            await safe_edit(q, "✅ 2 parts me send ho gaya.", parse_mode=ParseMode.MARKDOWN)

            try:
                os.remove(part1)
                os.remove(part2)
            except Exception:
                pass

    except Exception as e:
        # ✅ clear upload fail
        await safe_edit(
            q,
            f"❌ *FAILED*\nUpload error:\n`{e}`",
            parse_mode=ParseMode.MARKDOWN,
        )
    finally:
        try:
            os.remove(path)
        except Exception:
            pass


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    app.add_handler(CallbackQueryHandler(on_quality_click, pattern=r"^dl\|"))
    print("✅ Bot running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":

    main()
