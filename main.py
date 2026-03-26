import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes,
)
from config import Config
from db import Database
from youtube_client import YouTubeClient
from handlers import Handlers

logging.basicConfig(level=logging.INFO)


async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logging.error("Unhandled exception", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(
            "❌ Something went wrong. Please try again."
        )


def main():
    db = Database(Config.DB_PATH)
    yt = YouTubeClient(Config.YOUTUBE_API_KEY)
    h = Handlers(db, yt)

    scheduler = AsyncIOScheduler()

    # post_init fires inside run_polling()'s event loop — safe to start AsyncIOScheduler here
    async def _post_init(application: Application) -> None:
        scheduler.add_job(
            h.job_new_video_check,
            "interval",
            seconds=600,
            args=[application.bot],
            next_run_time=datetime.now() + timedelta(seconds=30),
            id="new_video_check",
        )
        scheduler.add_job(
            h.job_live_check,
            "interval",
            seconds=300,
            args=[application.bot],
            next_run_time=datetime.now() + timedelta(seconds=60),
            id="live_check",
        )
        scheduler.start()

    async def _post_shutdown(_: Application) -> None:
        scheduler.shutdown(wait=False)

    app = (
        Application.builder()
        .token(Config.TELEGRAM_BOT_TOKEN)
        .job_queue(None)           # disables PTB JobQueue — prevents Python 3.13 weakref crash
        .post_init(_post_init)     # starts APScheduler inside the running event loop
        .post_shutdown(_post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start",         h.start))
    app.add_handler(CommandHandler("help",          h.cmd_help))
    app.add_handler(CommandHandler("add_channel",   h.add_channel))
    app.add_handler(CommandHandler("list_channels", h.list_channels))
    app.add_handler(CommandHandler("check_videos",  h.check_videos))
    app.add_handler(CommandHandler("top_videos",    h.top_videos))
    app.add_handler(CommandHandler("upgrade",       h.upgrade))
    app.add_handler(CommandHandler("grant_pro",     h.cmd_grant_pro))
    app.add_handler(CommandHandler("admin_help",         h.admin_help))
    app.add_handler(CommandHandler("admin_users",        h.admin_users))
    app.add_handler(CommandHandler("admin_user",         h.admin_user))
    app.add_handler(CommandHandler("admin_set_pro_desc", h.admin_set_pro_desc))
    app.add_handler(CommandHandler("admin_on",           h.admin_on))
    app.add_handler(CommandHandler("admin_off",          h.admin_off))
    app.add_handler(CommandHandler("block_user",         h.block_user))
    app.add_handler(CommandHandler("unblock_user",       h.unblock_user))
    app.add_handler(CommandHandler("disable_pro",        h.disable_pro))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, h.handle_text))
    app.add_handler(CallbackQueryHandler(h.handle_callback))
    app.add_error_handler(_error_handler)

    print("Bot is running... Press Ctrl+C to stop.")
    app.run_polling()


if __name__ == "__main__":
    main()
