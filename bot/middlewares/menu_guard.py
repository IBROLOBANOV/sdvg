"""
Системный фикс: без этого middleware нажатие любой кнопки главного меню
во время активного FSM-сценария (например, во время ввода дедлайна)
проглатывалось хэндлером текущего состояния вместо перехода в нужный
раздел — потому что F.text | F.voice в этих хэндлерах матчит вообще
любой текст, включая текст кнопок меню.

Middleware стоит перед диспетчеризацией: если во входящем сообщении текст
совпадает с одной из кнопок главного меню и сейчас активен какой-то
FSM-стейт — просто сбрасываем стейт ДО того, как хэндлеры начнут
проверять фильтры. Тогда специфичный для состояния хэндлер уже не
заматчится (у него State-фильтр требует конкретное состояние), и
управление свободно попадает в обычный хэндлер кнопки меню.
"""
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from bot.keyboards.reply import MENU_BUTTONS


class MenuGuardMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and event.text in MENU_BUTTONS:
            state = data.get("state")
            if state is not None and await state.get_state() is not None:
                await state.clear()
        return await handler(event, data)
