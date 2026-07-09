import logging
import os
from random import choice
from uuid import uuid4

from dotenv import load_dotenv
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LabeledPrice,
    Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
)

from .db import (
    create_pending_order,
    get_product,
    mark_order_paid,
    masked_db_url,
    migrate,
    save_spread,
    upsert_user,
)
from .tarot import build_paid_spread, draw_preview_spread

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
WITCH_FILE_ID = os.getenv("WITCH_FILE_ID", "")

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set")

PREVIEW_CACHE: dict[int, dict] = {}

TOPIC_LABELS = {
    "one_question": "🔮 Один вопрос",
    "relationship": "💞 Отношения",
    "career": "💼 Работа и деньги",
    "present": "🌿 Настоящее",
    "future": "✨ Будущее",
}

PREVIEW_VARIANTS = {
    "one_question": [
        "Карты уже сложились в очень конкретный ответ. Хочешь, я раскрою смысл глубже? 💫",
        "Здесь уже читается важная линия. Открыть полное толкование? ✨",
        "У этого расклада есть очень ясный нерв. Хочешь увидеть подробный разбор? 🌙",
        "Расклад уже показывает суть ситуации. Готова открыть подробное толкование? 🔮",
        "Эти карты не случайны — в них уже есть ответ. Показать полный разбор? 🕯",
    ],
    "relationship": [
        "Между этими картами очень чувствуется динамика вашей связи. Хочешь полное толкование? 💞",
        "Здесь уже видно, что происходит между вами глубже, чем кажется. Открыть разбор? ✨",
        "Карты хорошо показывают чувства, напряжение и вектор отношений. Хочешь узнать подробности? 🌹",
        "В этом раскладе уже читается эмоциональная правда вашей связи. Открыть её полностью? 💌",
        "Здесь есть подсказка и про чувства, и про перспективу пары. Продолжим? 🌙",
    ],
    "career": [
        "Здесь уже заметен рабочий и денежный вектор. Хочешь открыть подробное толкование? 💼",
        "Карты подсветили важную тему роста и опоры. Разобрать всё глубже? 📈",
        "Этот расклад может показать, куда сейчас действительно стоит вкладывать силы. Открыть? 💸",
        "Здесь уже видна точка роста и тема ресурсов. Посмотрим глубже? 🧿",
        "Карты хорошо показывают, где в работе и деньгах скрыт главный акцент. Открыть разбор? ✨",
    ],
    "present": [
        "Карты очень точно поймали твой текущий момент. Хочешь полное прочтение? 🌿",
        "Здесь уже видно, чем наполнено твоё состояние сейчас. Открыть разбор? 🕯",
        "Расклад показывает не только внешний фон, но и внутреннее состояние. Продолжим? ✨",
        "В этих картах очень точно считывается твоя нынешняя точка. Показать весь смысл? 🌙",
        "Сейчас расклад говорит о тебе очень прямо. Открыть полное толкование? 💫",
    ],
    "future": [
        "Здесь уже намечается ближайший вектор событий. Хочешь полное толкование? ✨",
        "Карты показывают, куда может повернуть ситуация дальше. Разобрать подробно? 🔮",
        "В будущем уже читаются важные тенденции. Открыть полный разбор? 🌠",
        "Этот расклад уже подсвечивает, что начинает складываться впереди. Открыть? 🕯",
        "Будущий ход событий здесь уже ощутим. Посмотрим глубже? 💫",
    ],
}

UNLOCK_LABELS = {
    "one_question": "по твоему вопросу",
    "relationship": "по теме отношений",
    "career": "по теме работы и денег",
    "present": "по текущему состоянию",
    "future": "по ближайшему будущему",
}


def build_topic_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton(TOPIC_LABELS["one_question"], callback_data="topic:one_question")],
        [InlineKeyboardButton(TOPIC_LABELS["relationship"], callback_data="topic:relationship")],
        [InlineKeyboardButton(TOPIC_LABELS["career"], callback_data="topic:career")],
        [InlineKeyboardButton(TOPIC_LABELS["present"], callback_data="topic:present")],
        [InlineKeyboardButton(TOPIC_LABELS["future"], callback_data="topic:future")],
    ]
    return InlineKeyboardMarkup(keyboard)


def build_unlock_keyboard(product_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("💌 Получить толкование", callback_data=f"unlock:{product_id}")]]
    )


def build_pay_keyboard(product_id: str, stars: int = 25) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(f"💳 Открыть толкование за {stars} Stars", callback_data=f"pay:{product_id}")]]
    )


def build_preview_text(cards: list[str], product_id: str) -> str:
    numbered = "\n".join(f"{i + 1}. <b>{card}</b>" for i, card in enumerate(cards))
    topic_title = TOPIC_LABELS.get(product_id, "🔮 Расклад")
    preview_text = choice(PREVIEW_VARIANTS.get(product_id, PREVIEW_VARIANTS["one_question"]))
    return (
        f"{topic_title}\n\n"
        f"🃏 <b>Тебе выпали карты:</b>\n\n"
        f"{numbered}\n\n"
        f"{preview_text}"
    )


async def safe_send_cards(chat_id: int, image_urls: list[str], context: ContextTypes.DEFAULT_TYPE) -> None:
    clean_urls = [url for url in image_urls if isinstance(url, str) and url.strip()]

    if len(clean_urls) >= 2:
        try:
            media = [InputMediaPhoto(media=url) for url in clean_urls[:3]]
            await context.bot.send_media_group(chat_id=chat_id, media=media)
            return
        except BadRequest as e:
            log.warning("send_media_group failed: %s", e)

    for url in clean_urls[:3]:
        try:
            await context.bot.send_photo(chat_id=chat_id, photo=url)
        except BadRequest as e:
            log.warning("send_photo failed for %s: %s", url, e)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user is None or update.message is None:
        return

    upsert_user(user.id, user.username, user.first_name, "direct")

    if WITCH_FILE_ID:
        try:
            await update.message.reply_photo(photo=WITCH_FILE_ID)
        except BadRequest as e:
            log.warning("Failed to send WITCH_FILE_ID photo: %s", e)

    await update.message.reply_text(
        "Привет 🌙\n\n"
        "Выбери тему расклада, и я сразу покажу тебе выпавшие карты.\n"
        "После этого можно будет открыть полное толкование 💌",
        reply_markup=build_topic_keyboard(),
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return

    await update.message.reply_text(
        "Команды:\n"
        "/start — начать заново\n"
        "/support — чат поддержки\n\n"
        "Схема такая:\n"
        "1. Выбираешь тему\n"
        "2. Получаешь выпавшие карты\n"
        "3. Нажимаешь «Получить толкование»\n"
        "4. Оплачиваешь 25 Stars\n"
        "5. Получаешь полное толкование ✨"
    )


async def support_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return

    await update.message.reply_text(
        "Поддержка 🌙\n\n"
        "Если возник вопрос, напиши в чат поддержки:\n"
        "https://t.me/+oc9dzUKqajU3ZDJi"
    )


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Начать расклад"),
            BotCommand("support", "Поддержка"),
        ]
    )


async def topic_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or query.message is None or query.data is None:
        return

    await query.answer()

    product_id = query.data.split(":", 1)[1]
    spread = draw_preview_spread(product_id)
    PREVIEW_CACHE[query.from_user.id] = spread

    await safe_send_cards(query.message.chat_id, spread.get("image_urls", []), context)

    await query.message.reply_text(
        build_preview_text(spread["cards"], product_id),
        parse_mode="HTML",
        reply_markup=build_unlock_keyboard(product_id),
    )


async def unlock_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or query.message is None or query.data is None:
        return

    await query.answer()

    product_id = query.data.split(":", 1)[1]
    label = UNLOCK_LABELS.get(product_id, "по твоему запросу")

    product = get_product(product_id)
    if not product or not product.get("active"):
        await query.message.reply_text("Этот расклад сейчас недоступен.")
        return

    await query.message.reply_text(
        f"✨ Полное толкование уже готово {label}.\n\n"
        f"Чтобы открыть его, нажми кнопку ниже и оплати {product['price_stars']} Stars.",
        reply_markup=build_pay_keyboard(product_id, int(product["price_stars"])),
    )


async def pay_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or query.message is None or query.data is None:
        return

    await query.answer()

    product_id = query.data.split(":", 1)[1]
    user_id = query.from_user.id

    preview = PREVIEW_CACHE.get(user_id)
    if not preview or preview.get("product_id") != product_id:
        preview = draw_preview_spread(product_id)
        PREVIEW_CACHE[user_id] = preview

    product = get_product(product_id)
    if not product or not product.get("active"):
        await query.message.reply_text("Этот расклад сейчас недоступен.")
        return

    payload = f"spread:{product_id}:{user_id}:{uuid4()}"
    amount = int(product["price_stars"])

    create_pending_order(
        telegram_user_id=user_id,
        product_id=product_id,
        payload=payload,
        total_amount=amount,
        currency="XTR",
        source="telegram",
    )

    await context.bot.send_invoice(
        chat_id=query.message.chat_id,
        title=product["title"],
        description=product["description"],
        payload=payload,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=product["title"], amount=amount)],
        start_parameter=f"buy-{product_id}",
    )


async def precheckout_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    if query is None:
        return

    await query.answer(ok=True)


async def successful_payment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if message is None or message.successful_payment is None or message.from_user is None:
        return

    payment = message.successful_payment
    telegram_user_id = message.from_user.id
    payload = payment.invoice_payload

    row = mark_order_paid(
        payload=payload,
        telegram_user_id=telegram_user_id,
        charge_id=payment.telegram_payment_charge_id,
        total_amount=payment.total_amount,
        currency=payment.currency,
    )

    if not row:
        await message.reply_text(
            "Оплата прошла, но заказ не найден. Напиши в поддержку, и мы всё исправим:\n"
            "https://t.me/+oc9dzUKqajU3ZDJi"
        )
        return

    product_id = row["product_id"]
    preview = PREVIEW_CACHE.get(telegram_user_id)

    if not preview or preview.get("product_id") != product_id:
        preview = draw_preview_spread(product_id)
        PREVIEW_CACHE[telegram_user_id] = preview

    spread = build_paid_spread(product_id, preview["cards"])

    save_spread(
        telegram_user_id=telegram_user_id,
        payload=payload,
        spread_type=product_id,
        cards=spread["cards"],
        interpretation=spread["interpretation"],
    )

    await message.reply_text("✨ Оплата прошла успешно! Открываю твоё полное толкование...")
    await message.reply_text(spread["interpretation"], parse_mode="HTML")

    PREVIEW_CACHE.pop(telegram_user_id, None)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Unhandled error while processing update", exc_info=context.error)


def main():
    log.info("Starting bot with DB %s", masked_db_url())
    migrate()

    application = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("support", support_cmd))
    application.add_handler(CallbackQueryHandler(topic_callback, pattern=r"^topic:"))
    application.add_handler(CallbackQueryHandler(unlock_callback, pattern=r"^unlock:"))
    application.add_handler(CallbackQueryHandler(pay_callback, pattern=r"^pay:"))
    application.add_handler(PreCheckoutQueryHandler(precheckout_callback))
    application.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_callback))
    application.add_error_handler(on_error)
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
