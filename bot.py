import os
from telegram import Update, WebAppInfo, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, ContextTypes

BOT_TOKEN = os.getenv("BOT_TOKEN")
WEB_APP_URL = "https://jhbd707-lgtm.github.io/tavrocoin/"

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [[
        InlineKeyboardButton(
            "🚀 Открыть TAVRO COIN",
            web_app=WebAppInfo(url=WEB_APP_URL)
        )
    ]]

    await update.message.reply_text(
        "Добро пожаловать в TAVRO COIN! 🪙\n\n"
        "Собирайте монеты и выполняйте задания!",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "TAVRO COIN 🪙\nНажмите /start, чтобы открыть приложение."
    )

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN не найден!")

    port = int(os.environ.get("PORT", "10000"))
    render_url = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))

    app.run_webhook(
        listen="0.0.0.0",
        port=port,
        url_path="tavrocoin-webhook",
        webhook_url=f"{render_url}/tavrocoin-webhook"
    )

if __name__ == "__main__":
    main()
