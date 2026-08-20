from typing import List, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    BOT_TOKEN: str
    GROQ_API_KEY: str
    DATABASE_URL: str = "sqlite+aiosqlite:///data/bot.db"
    TIMEZONE: str = "Europe/Moscow"
    # Пустой список = бот открыт для всех. Формат в .env: 123,456,789
    ALLOWED_TELEGRAM_IDS: List[int] = Field(default_factory=list)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("ALLOWED_TELEGRAM_IDS", mode="before")
    @classmethod
    def _parse_ids(cls, value: Optional[str]):
        if value is None or value == "":
            return []
        if isinstance(value, list):
            return value
        return [int(p.strip()) for p in str(value).split(",") if p.strip()]


config = Settings()
