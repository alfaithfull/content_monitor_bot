import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    YOUTUBE_API_KEY   = os.getenv("YOUTUBE_API_KEY")
    DB_PATH           = "bot.db"
    ADMIN_ID          = int(os.getenv("ADMIN_ID", 0))  # set ADMIN_ID in .env