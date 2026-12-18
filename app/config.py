import os
from dataclasses import dataclass

@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv('DATABASE_URL', 'postgresql+psycopg://anonbot:CHANGE_ME@localhost:5432/anonbot')
    redis_url: str = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
    admin_api_token: str = os.getenv('ADMIN_API_TOKEN', '')
    payment_webhook_secret: str = os.getenv('PAYMENT_WEBHOOK_SECRET', '')
    bot_token: str = os.getenv('BOT_TOKEN', '')
    profile_review_chat_id: str = os.getenv('PROFILE_REVIEW_CHAT_ID', '')
    payment_log_chat_id: str = os.getenv('PAYMENT_LOG_CHAT_ID', '')
    reports_chat_id: str = os.getenv('REPORTS_CHAT_ID', '')
    app_env: str = os.getenv('APP_ENV', 'production')
    admin_actor_id: int = int(os.getenv('ADMIN_ACTOR_ID', '0'))

settings = Settings()
