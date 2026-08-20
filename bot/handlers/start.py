from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.requests import get_or_create_user
from bot.keyboards.reply import get_main_menu

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession):
    await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await message.answer(
        "Привет! Я — твой ADHD-ассистент.\n"
        "Помогу фокусироваться, не выгорать и держать ритм.",
        reply_markup=get_main_menu(),
    )
