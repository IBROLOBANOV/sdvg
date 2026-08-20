from typing import Any, Awaitable, Callable, Dict
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from bot.config import config


class AuthMiddleware(BaseMiddleware):
    """Если ALLOWED_TELEGRAM_IDS задан — пускает только их. Иначе открыт всем."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if not config.ALLOWED_TELEGRAM_IDS:
            return await handler(event, data)

        user = data.get("event_from_user")
        if user is not None and user.id in config.ALLOWED_TELEGRAM_IDS:
            return await handler(event, data)
        return None
