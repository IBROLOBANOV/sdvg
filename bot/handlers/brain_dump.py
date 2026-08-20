from aiogram import Router, F
from aiogram.filters import StateFilter
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.requests import (
    add_brain_dump,
    get_or_create_user,
    get_unprocessed_brain_dumps,
    get_golden_thoughts,
    get_brain_dump_by_id,
    update_brain_dump_content,
    mark_brain_dump_golden,
    delete_brain_dump,
)
from bot.keyboards.inline import (
    IdeaBankMenuCallback,
    IdeaPickCallback,
    IdeaEditorActionCallback,
    get_idea_bank_menu_kb,
    get_idea_pick_kb,
    get_idea_editor_kb,
    get_new_task_horizon_keyboard,
    get_cancel_kb,
)
from bot.keyboards.reply import MENU_BUTTONS
from bot.services.stt_groq import transcribe_voice, GroqAPIError
from bot.states.fsm_states import QuickDump, EditIdea, CreateTask
from bot.utils.fsm import start_fsm_session, expire_if_needed

router = Router()
MAX_VOICE_SECONDS = 60


# ──────────────────────────────────────────────────────────────────────────
# Главное меню Банка идей
# ──────────────────────────────────────────────────────────────────────────

async def _render_menu_text_kb(session: AsyncSession, internal_user_id: int):
    inbox = await get_unprocessed_brain_dumps(session, internal_user_id)
    golden = await get_golden_thoughts(session, internal_user_id)
    return "⚜️ <b>Банк идей</b>\n\nЧто делаем?", get_idea_bank_menu_kb(len(inbox), len(golden))


@router.message(F.text == "⚜️Банк идей")
async def idea_bank_menu(message: Message, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    text, kb = await _render_menu_text_kb(session, user.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "idea_menu_back")
async def back_to_menu(callback: CallbackQuery, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    text, kb = await _render_menu_text_kb(session, user.id)
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# 📌 Сбросить мысль
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(IdeaBankMenuCallback.filter(F.action == "quick"))
async def start_quick_dump(callback: CallbackQuery, state: FSMContext):
    await start_fsm_session(state)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("📌 Напиши или наговори мысль:", reply_markup=get_cancel_kb())
    await state.set_state(QuickDump.waiting_text)
    await callback.answer()


@router.message(QuickDump.waiting_text, F.text | F.voice)
async def save_quick_dump(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Начни заново через «⚜️Банк идей».")
        return

    text = message.text
    if message.voice:
        if message.voice.duration > MAX_VOICE_SECONDS:
            await message.answer("⏳ Максимальная длина голосового — 60 секунд.")
            return
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши мысль текстом.")
            return

    if not text or not text.strip():
        await message.answer("Не расслышал мысль. Попробуй еще раз.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await add_brain_dump(session, user.id, text.strip())
    await session.commit()
    await state.clear()
    await message.answer("📥 Сохранено в Банке идей.")


# ──────────────────────────────────────────────────────────────────────────
# 🫙 Банка идей / ✨ Золотые идеи — списки
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(IdeaBankMenuCallback.filter(F.action.in_({"inbox", "golden"})))
async def show_idea_list(callback: CallbackQuery, callback_data: IdeaBankMenuCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    source = callback_data.action
    if source == "inbox":
        thoughts = await get_unprocessed_brain_dumps(session, user.id)
        title = "🫙 <b>Банка идей</b>"
        empty_text = "Банка идей пуста."
    else:
        thoughts = await get_golden_thoughts(session, user.id)
        title = "✨ <b>Золотые идеи</b>"
        empty_text = "Золотых идей пока нет."

    if not thoughts:
        await callback.message.edit_text(f"{title}\n\n{empty_text}", reply_markup=get_idea_pick_kb([], source))
        await callback.answer()
        return

    lines = [f"{i}. {t.content}" for i, t in enumerate(thoughts, 1)]
    await callback.message.edit_text(f"{title}\n\n" + "\n".join(lines), reply_markup=get_idea_pick_kb(thoughts, source))
    await callback.answer()


@router.callback_query(IdeaPickCallback.filter())
async def open_idea_editor(callback: CallbackQuery, callback_data: IdeaPickCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    dump = await get_brain_dump_by_id(session, callback_data.dump_id)
    if not dump or dump.user_id != user.id:
        await callback.answer("Мысль не найдена.", show_alert=True)
        return
    await callback.message.edit_text(
        f"💭 <b>Мысль</b>\n\n{dump.content}",
        reply_markup=get_idea_editor_kb(dump.id, callback_data.source),
    )
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# Редактор мысли: перевести в задачу / редактировать / в золотые / удалить
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(IdeaEditorActionCallback.filter(F.action == "back"))
async def editor_back(callback: CallbackQuery, callback_data: IdeaEditorActionCallback, session: AsyncSession):
    await show_idea_list(callback, IdeaBankMenuCallback(action=callback_data.source), session)


@router.callback_query(IdeaEditorActionCallback.filter(F.action == "to_task"))
async def idea_to_task(callback: CallbackQuery, callback_data: IdeaEditorActionCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    dump = await get_brain_dump_by_id(session, callback_data.dump_id)
    if not dump or dump.user_id != user.id:
        await callback.answer("Мысль не найдена.", show_alert=True)
        return

    await start_fsm_session(state)
    await state.update_data(new_task_title=dump.content, source_dump_id=dump.id)
    await callback.message.edit_text(
        f"➡️ Превращаем в задачу: «{dump.content}»\n\nНа какой срок?",
        reply_markup=get_new_task_horizon_keyboard(),
    )
    await state.set_state(CreateTask.waiting_horizon)
    await callback.answer()


@router.callback_query(IdeaEditorActionCallback.filter(F.action == "save_golden"))
async def idea_save_golden(callback: CallbackQuery, callback_data: IdeaEditorActionCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    dump = await get_brain_dump_by_id(session, callback_data.dump_id)
    if not dump or dump.user_id != user.id:
        await callback.answer("Мысль не найдена.", show_alert=True)
        return

    await mark_brain_dump_golden(session, dump.id)
    await session.commit()
    await callback.answer("⭐ Сохранено в Золотые идеи")
    await show_idea_list(callback, IdeaBankMenuCallback(action=callback_data.source), session)


@router.callback_query(IdeaEditorActionCallback.filter(F.action == "delete"))
async def idea_delete(callback: CallbackQuery, callback_data: IdeaEditorActionCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    dump = await get_brain_dump_by_id(session, callback_data.dump_id)
    if not dump or dump.user_id != user.id:
        await callback.answer("Мысль не найдена.", show_alert=True)
        return

    await delete_brain_dump(session, dump.id)
    await session.commit()
    await callback.answer("🗑 Удалено")
    await show_idea_list(callback, IdeaBankMenuCallback(action=callback_data.source), session)


@router.callback_query(IdeaEditorActionCallback.filter(F.action == "edit"))
async def start_idea_edit(callback: CallbackQuery, callback_data: IdeaEditorActionCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    dump = await get_brain_dump_by_id(session, callback_data.dump_id)
    if not dump or dump.user_id != user.id:
        await callback.answer("Мысль не найдена.", show_alert=True)
        return

    await start_fsm_session(state)
    await state.update_data(edit_dump_id=dump.id, edit_dump_source=callback_data.source)
    await callback.message.edit_text(f"Текущий текст: «{dump.content}»\n\nНапиши новый текст (или голосом):")
    await state.set_state(EditIdea.waiting_new_text)
    await callback.answer()


@router.message(EditIdea.waiting_new_text, F.text | F.voice)
async def save_idea_edit(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Открой мысль заново в «⚜️Банк идей».")
        return

    text = message.text
    if message.voice:
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши текст вручную.")
            return

    content = (text or "").strip()
    if not content:
        await message.answer("Текст не должен быть пустым.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    data = await state.get_data()
    dump = await get_brain_dump_by_id(session, data.get("edit_dump_id"))
    if not dump or dump.user_id != user.id:
        await state.clear()
        await message.answer("Мысль не найдена.")
        return
    dump = await update_brain_dump_content(session, dump.id, content)

    await session.commit()
    source = data.get("edit_dump_source", "inbox")
    await state.clear()
    await message.answer(
        f"✅ Обновлено: «{content}»",
        reply_markup=get_idea_editor_kb(dump.id, source),
    )


# ──────────────────────────────────────────────────────────────────────────
# Автоматический ловец: любая мысль вне сценариев -> сразу в Банку идей
# ──────────────────────────────────────────────────────────────────────────

@router.message(StateFilter(None), F.voice)
async def catch_all_voice(message: Message, session: AsyncSession):
    if message.voice.duration > MAX_VOICE_SECONDS:
        await message.answer("⏳ Максимальная длина голосового — 60 секунд. Пришли более короткое сообщение.")
        return
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    try:
        text = await transcribe_voice(message.bot, message.voice.file_id)
    except GroqAPIError:
        await message.answer("⚠️ Не удалось распознать голос. Напиши эту мысль текстом — я всё сохраню!")
        return
    if not text or not text.strip():
        return
    await add_brain_dump(session, user.id, text.strip())
    await session.commit()
    await message.answer("📥 Мысль сохранена в Банке идей.")


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def catch_all_text(message: Message, session: AsyncSession):
    if message.text in MENU_BUTTONS:
        return
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await add_brain_dump(session, user.id, message.text.strip())
    await session.commit()
    await message.answer("📥 Мысль сохранена в Банке идей.")
