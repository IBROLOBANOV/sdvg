from datetime import date, datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import HabitLog
from bot.database.requests import (
    create_habit,
    get_active_habits,
    get_habit_by_id,
    get_or_create_user,
    log_habit,
    update_habit_title,
    delete_habit,
    set_habit_reminder_time,
    set_habit_challenge,
)
from bot.keyboards.inline import (
    HabitMenuActionCallback,
    HabitPickCallback,
    HabitDeleteConfirmCallback,
    get_habit_action_row,
    get_habit_action_row_2,
    get_habit_action_row_3,
    get_habit_pick_keyboard,
    get_habit_delete_confirm_keyboard,
    get_cancel_kb,
)
from bot.services.stt_groq import transcribe_voice, GroqAPIError
from bot.states.fsm_states import CreateHabit, EditHabit, SetHabitTime, SetHabitChallenge
from bot.utils.deadline_parser import parse_time_only
from bot.config import config
from bot.utils.fsm import start_fsm_session, expire_if_needed

router = Router()


class HabitLogCallback(CallbackData, prefix="habit_log"):
    habit_id: int


def local_today(tz_name: str = config.TIMEZONE) -> date:
    return datetime.now(ZoneInfo(tz_name)).date()


async def _build_habits_keyboard(session: AsyncSession, internal_user_id: int, tz_name: str) -> InlineKeyboardMarkup:
    habits = await get_active_habits(session, internal_user_id)
    today = local_today(tz_name)
    builder = InlineKeyboardBuilder()
    for habit in habits:
        stmt = select(HabitLog).where(HabitLog.habit_id == habit.id, HabitLog.date == today)
        result = await session.execute(stmt)
        log_entry = result.scalar_one_or_none()
        mark = "✅ " if (log_entry and log_entry.is_completed) else "▫️ "
        label = f"{mark}{habit.title}"
        if habit.reminder_time:
            label += f" — {habit.reminder_time}"
        if habit.challenge_days:
            label += f" (🔥{habit.current_streak}/{habit.challenge_days})"
        elif habit.reminder_time:
            label += f" (🔥{habit.current_streak})"
        builder.button(text=label, callback_data=HabitLogCallback(habit_id=habit.id))
    builder.adjust(1)

    if habits:
        builder.row(*get_habit_action_row())
        builder.row(*get_habit_action_row_2())
        builder.row(*get_habit_action_row_3())
    else:
        builder.row(get_habit_action_row()[0])

    return builder.as_markup()


@router.message(F.text == "🧘 Трекер привычек")
async def show_habits(message: Message, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    habits = await get_active_habits(session, user.id)

    kb = await _build_habits_keyboard(session, user.id, user.timezone)
    if not habits:
        await message.answer("У тебя пока нет привычек для отслеживания.", reply_markup=kb)
        return

    await message.answer(
        "🧘 Отметь, что сегодня удалось сделать.\n"
        "<i>Привычки со временем (⏰) — это взятое обязательство: пропуск снимает сердечко.</i>",
        reply_markup=kb,
    )


@router.callback_query(HabitLogCallback.filter())
async def toggle_habit_log(callback: CallbackQuery, callback_data: HabitLogCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)

    habit = await get_habit_by_id(session, callback_data.habit_id)
    if not habit or habit.user_id != user.id:
        await callback.answer("Привычка не найдена.", show_alert=True)
        return

    today = local_today(user.timezone)
    stmt = select(HabitLog).where(HabitLog.habit_id == callback_data.habit_id, HabitLog.date == today)
    result = await session.execute(stmt)
    existing = result.scalar_one_or_none()
    already_done = bool(existing and existing.is_completed)

    await log_habit(session, callback_data.habit_id, today, is_completed=not already_done)
    await session.commit()
    await callback.answer("✅ Отмечено" if not already_done else "Отметка снята")

    kb = await _build_habits_keyboard(session, user.id, user.timezone)
    await callback.message.edit_reply_markup(reply_markup=kb)


# ──────────────────────────────────────────────────────────────────────────
# ➕ Добавить привычку
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(HabitMenuActionCallback.filter(F.action == "add"))
async def start_add_habit(callback: CallbackQuery, state: FSMContext):
    await start_fsm_session(state)
    await callback.message.answer("📝 Название новой привычки (текстом или голосом):", reply_markup=get_cancel_kb())
    await state.set_state(CreateHabit.waiting_title)
    await callback.answer()


@router.message(CreateHabit.waiting_title, F.text | F.voice)
async def add_habit_title(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Начни заново через «🧘 Трекер привычек».")
        return

    text = message.text
    if message.voice:
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши название текстом.")
            return

    title = (text or "").strip()
    if not title:
        await message.answer("Название не должно быть пустым.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await create_habit(session, user.id, title)
    await session.commit()
    await state.clear()

    kb = await _build_habits_keyboard(session, user.id, user.timezone)
    await message.answer(f"✅ Привычка «{title}» добавлена.", reply_markup=kb)


# ──────────────────────────────────────────────────────────────────────────
# ✏️ Изменить название
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(HabitMenuActionCallback.filter(F.action == "edit"))
async def start_pick_habit_to_edit(callback: CallbackQuery, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habits = await get_active_habits(session, user.id)
    if not habits:
        await callback.answer("Привычек пока нет.", show_alert=True)
        return
    await callback.message.answer(
        "Какую привычку изменить?",
        reply_markup=get_habit_pick_keyboard(habits, mode="edit"),
    )
    await callback.answer()


@router.callback_query(HabitPickCallback.filter(F.mode == "edit"))
async def pick_habit_to_edit(callback: CallbackQuery, callback_data: HabitPickCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habit = await get_habit_by_id(session, callback_data.habit_id)
    if not habit or habit.user_id != user.id:
        await callback.answer("Привычка не найдена.", show_alert=True)
        return

    await start_fsm_session(state)
    await state.update_data(edit_habit_id=habit.id)
    await callback.message.edit_text(f"Текущее название: «{habit.title}»\n\nНапиши новое название:")
    await state.set_state(EditHabit.waiting_new_title)
    await callback.answer()


@router.message(EditHabit.waiting_new_title, F.text)
async def save_habit_title(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла.")
        return

    title = message.text.strip()
    if not title:
        await message.answer("Название не должно быть пустым.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    data = await state.get_data()
    habit = await get_habit_by_id(session, data.get("edit_habit_id"))
    if not habit or habit.user_id != user.id:
        await state.clear()
        await message.answer("Привычка не найдена.")
        return
    habit = await update_habit_title(session, habit.id, title)

    await session.commit()
    await state.clear()

    kb = await _build_habits_keyboard(session, user.id, user.timezone)
    await message.answer(f"✅ Название обновлено: «{title}»", reply_markup=kb)


# ──────────────────────────────────────────────────────────────────────────
# Регулярное время (обязательство + напоминание)
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(HabitMenuActionCallback.filter(F.action == "time"))
async def start_pick_habit_for_time(callback: CallbackQuery, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habits = await get_active_habits(session, user.id)
    if not habits:
        await callback.answer("Привычек пока нет.", show_alert=True)
        return
    await callback.message.answer(
        "Для какой привычки настроить время?",
        reply_markup=get_habit_pick_keyboard(habits, mode="time"),
    )
    await callback.answer()


@router.callback_query(HabitPickCallback.filter(F.mode == "time"))
async def pick_habit_for_time(callback: CallbackQuery, callback_data: HabitPickCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habit = await get_habit_by_id(session, callback_data.habit_id)
    if not habit or habit.user_id != user.id:
        await callback.answer("Привычка не найдена.", show_alert=True)
        return

    await start_fsm_session(state)
    await state.update_data(time_habit_id=habit.id)
    current = f" (сейчас {habit.reminder_time})" if habit.reminder_time else ""
    await callback.message.edit_text(
        f"⏰ Во сколько напоминать про «{habit.title}»?{current}\n\n"
        "Напиши время (18:00, 1800, 8) или «без» — чтобы убрать обязательство и напоминание.",
        reply_markup=get_cancel_kb(),
    )
    await state.set_state(SetHabitTime.waiting_time)
    await callback.answer()


@router.message(SetHabitTime.waiting_time, F.text)
async def save_habit_time(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла.")
        return

    status, hm = parse_time_only(message.text)
    if status == "invalid":
        await message.answer("Не понял время 🤔 Напиши, например: 08:00, 0800 или «без».")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    data = await state.get_data()
    habit_id = data.get("time_habit_id")

    habit = await get_habit_by_id(session, habit_id)
    if not habit or habit.user_id != user.id:
        await state.clear()
        await message.answer("Привычка не найдена.")
        return

    if status == "none":
        habit = await set_habit_reminder_time(session, habit_id, None)
        reply = "🔕 Время убрано — привычка снова необязательна (без напоминаний и штрафа)."
    else:
        time_str = f"{hm[0]:02d}:{hm[1]:02d}"
        habit = await set_habit_reminder_time(session, habit_id, time_str)
        reply = f"⏰ Буду напоминать про «{habit.title if habit else ''}» в {time_str}. Пропуск теперь стоит сердечка."

    await session.commit()
    await state.clear()

    kb = await _build_habits_keyboard(session, user.id, user.timezone)
    await message.answer(reply, reply_markup=kb)


# ──────────────────────────────────────────────────────────────────────────
# 🎯 Личный челлендж (например, 100 дней)
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(HabitMenuActionCallback.filter(F.action == "challenge"))
async def start_pick_habit_for_challenge(callback: CallbackQuery, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habits = await get_active_habits(session, user.id)
    if not habits:
        await callback.answer("Привычек пока нет.", show_alert=True)
        return
    await callback.message.answer(
        "Для какой привычки поставить челлендж?",
        reply_markup=get_habit_pick_keyboard(habits, mode="challenge"),
    )
    await callback.answer()


@router.callback_query(HabitPickCallback.filter(F.mode == "challenge"))
async def pick_habit_for_challenge(callback: CallbackQuery, callback_data: HabitPickCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habit = await get_habit_by_id(session, callback_data.habit_id)
    if not habit or habit.user_id != user.id:
        await callback.answer("Привычка не найдена.", show_alert=True)
        return

    await start_fsm_session(state)
    await state.update_data(challenge_habit_id=habit.id)
    current = f" (сейчас {habit.challenge_days} дней)" if habit.challenge_days else ""
    note = "" if habit.reminder_time else "\n\n⚠️ У этой привычки не задано время — стрик по ней не будет расти без ⏰."
    await callback.message.edit_text(
        f"🎯 На сколько дней ставим челлендж для «{habit.title}»?{current}\n\n"
        f"Напиши число (например 100) или «без» — чтобы убрать челлендж.{note}",
        reply_markup=get_cancel_kb(),
    )
    await state.set_state(SetHabitChallenge.waiting_days)
    await callback.answer()


@router.message(SetHabitChallenge.waiting_days, F.text)
async def save_habit_challenge(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла.")
        return

    raw = message.text.strip().lower()
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    data = await state.get_data()
    habit_id = data.get("challenge_habit_id")

    habit = await get_habit_by_id(session, habit_id)
    if not habit or habit.user_id != user.id:
        await state.clear()
        await message.answer("Привычка не найдена.")
        return

    if raw in ("без", "нет", "-"):
        habit = await set_habit_challenge(session, habit_id, None)
        reply = "🔕 Челлендж снят."
    elif raw.isdigit() and int(raw) > 0:
        days = int(raw)
        habit = await set_habit_challenge(session, habit_id, days)
        reply = f"🎯 Челлендж «{days} дней» для «{habit.title if habit else ''}» установлен!"
    else:
        await message.answer("Напиши целое число дней (например 100) или «без».")
        return

    await session.commit()
    await state.clear()

    kb = await _build_habits_keyboard(session, user.id, user.timezone)
    await message.answer(reply, reply_markup=kb)


# ──────────────────────────────────────────────────────────────────────────
# 🗑 Удалить привычку (насовсем, с подтверждением)
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(HabitMenuActionCallback.filter(F.action == "delete"))
async def start_pick_habit_to_delete(callback: CallbackQuery, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habits = await get_active_habits(session, user.id)
    if not habits:
        await callback.answer("Привычек пока нет.", show_alert=True)
        return
    await callback.message.answer(
        "Какую привычку удалить?",
        reply_markup=get_habit_pick_keyboard(habits, mode="delete"),
    )
    await callback.answer()


@router.callback_query(HabitPickCallback.filter(F.mode == "delete"))
async def pick_habit_to_delete(callback: CallbackQuery, callback_data: HabitPickCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habit = await get_habit_by_id(session, callback_data.habit_id)
    if not habit or habit.user_id != user.id:
        await callback.answer("Привычка не найдена.", show_alert=True)
        return
    await callback.message.edit_text(
        f"🗑 Удалить привычку «{habit.title}»? Вместе с ней удалится вся история отметок. "
        "Это действие необратимо.",
        reply_markup=get_habit_delete_confirm_keyboard(habit.id),
    )
    await callback.answer()


@router.callback_query(HabitDeleteConfirmCallback.filter())
async def confirm_delete_habit(callback: CallbackQuery, callback_data: HabitDeleteConfirmCallback, session: AsyncSession):
    if callback_data.confirm == "no":
        await callback.message.edit_text("Отменено, привычка осталась на месте.")
        await callback.answer()
        return

    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    habit = await get_habit_by_id(session, callback_data.habit_id)
    if not habit or habit.user_id != user.id:
        await callback.answer("Привычка не найдена.", show_alert=True)
        return

    title = habit.title
    await delete_habit(session, habit.id)
    await session.commit()
    await callback.message.edit_text(f"🗑 Привычка «{title}» удалена насовсем.")
    await callback.answer()
