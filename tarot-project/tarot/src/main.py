import logging
import os
from uuid import uuid4

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from .db import masked_db_url, migrate, save_spread, upsert_user
from .tarot import build_paid_spread, draw_preview_spread

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set")

PREVIEW_CACHE: dict[int, dict] = {}

WITCH_IMAGE_URL = "https://user-gen-media-assets.s3.amazonaws.com/gpt4o_images/7b27872a-b1ff-41f0-8d38-fa9119dacf0c.png"


def build_topic_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("🔮 Один вопрос", callback_data="topic:one_question")],
        [InlineKeyboardButton("💞 Отношения", callback_data="topic:relationship")],
        [InlineKeyboardButton("💼 Работа и деньги", callback_data="topic:career")],
        [InlineKeyboardButton("🌿 Настоящее", callback_data="topic:present")],
        [InlineKeyboardButton("✨ Будущее", callback_data="topic:future")],
    ]
    return InlineKeyboardMarkup(keyboard)


def build_unlock_keyboard(product_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("💌 Получить толкование", callback_data=f"unlock:{product_id}")]]
    )


def build_pay_keyboard(product_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("💳 Открыть толкование за 25 Stars", callback_data=f"pay:{product_id}")]]
    )

def build_preview_text(cards: list[str]) -> str:
    numbered = "\n".join(f"{i + 1}. <b>{card}</b>" for i, card in enumerate(cards))
    return (
        "🃏 <b>Тебе выпали карты:</b>\n\n"
        f"{numbered}\n\n"
        "Хочешь, я расскажу, о чём они говорят? 💫"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user.id, user.username, user.first_name, "direct")

    await update.message.reply_photo(photo=WITCH_IMAGE_URL)

    await update.message.reply_text(
        "Привет 🌙\n\nВыбери тему расклада, и я сразу покажу тебе выпавшие карты. "
        "После этого можно будет открыть полное толкование 💌",
        reply_markup=build_topic_keyboard(),
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Команды:\n/start — начать заново\n/help — помощь\n\n"
        "Сначала выбираешь тему, потом смотришь карты, а затем открываешь толкование ✨"
    )


async def topic_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    product_id = query.data.split(":", 1)[1]
    spread = draw_preview_spread(product_id)
    PREVIEW_CACHE[query.from_user.id] = spread

    image_urls = spread.get("image_urls", [])
    if len(image_urls) >= 2:
        media = [InputMediaPhoto(media=url) for url in image_urls[:3]]
        await context.bot.send_media_group(chat_id=query.message.chat_id, media=media)
    elif len(image_urls) == 1:
        await context.bot.send_photo(chat_id=query.message.chat_id, photo=image_urls[0])

    await query.message.reply_text(
        build_preview_text(spread["cards"]),
        parse_mode="HTML",
        reply_markup=build_unlock_keyboard(product_id),
    )


async def unlock_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    product_id = query.data.split(":", 1)[1]

    await query.message.reply_text(
        "✨ Толкование уже готово.\n\nНажми кнопку ниже, чтобы открыть его.",
        reply_markup=build_pay_keyboard(product_id),
    )


async def pay_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    product_id = query.data.split(":", 1)[1]
    preview = PREVIEW_CACHE.get(query.from_user.id)

    if not preview or preview.get("product_id") != product_id:
        preview = draw_preview_spread(product_id)
        PREVIEW_CACHE[query.from_user.id] = preview

    spread = build_paid_spread(product_id, preview["cards"])
    payload = f"test:{product_id}:{query.from_user.id}:{uuid4()}"

    save_spread(
        telegram_user_id=query.from_user.id,
        payload=payload,
        spread_type=product_id,
        cards=spread["cards"],
        interpretation=spread["interpretation"],
    )

    await query.message.reply_text(spread["interpretation"], parse_mode="HTML")
    PREVIEW_CACHE.pop(query.from_user.id, None)


def main():
    log.info("Starting bot with DB %s", masked_db_url())
    migrate()

    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CallbackQueryHandler(topic_callback, pattern=r"^topic:"))
    application.add_handler(CallbackQueryHandler(unlock_callback, pattern=r"^unlock:"))
    application.add_handler(CallbackQueryHandler(pay_callback, pattern=r"^pay:"))
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
