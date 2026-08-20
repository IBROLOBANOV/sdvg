from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from bot.keyboards.reply import get_main_menu

router = Router()


async def cancel_fsm(state: FSMContext) -> None:
    await state.clear()


@router.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext):
    await cancel_fsm(state)
    await message.answer("❌ Текущий сценарий отменен. Вернул тебя в главное меню.", reply_markup=get_main_menu())


@router.callback_query(F.data == "fsm_cancel")
async def cancel_callback(callback: CallbackQuery, state: FSMContext):
    await cancel_fsm(state)
    await callback.answer("Сценарий отменен")
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer("❌ Сценарий отменен. Вернул тебя в главное меню.", reply_markup=get_main_menu())
