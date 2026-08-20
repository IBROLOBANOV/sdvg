from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import config
from bot.database.requests import (
    get_or_create_user, get_active_tasks, get_task_by_id, add_task, delete_task,
    mark_brain_dump_processed,
)
from bot.keyboards.inline import (
    HORIZON_LABELS,
    HorizonSwitchCallback,
    TaskMenuActionCallback,
    TaskPickCallback,
    TaskEditFieldCallback,
    TaskDeleteConfirmCallback,
    NewTaskHorizonCallback,
    DeadlineCallback,
    get_task_list_keyboard,
    get_task_pick_keyboard,
    get_task_edit_field_keyboard,
    get_task_delete_confirm_keyboard,
    get_new_task_horizon_keyboard,
    get_deadline_kb,
    get_cancel_kb,
)
from bot.states.fsm_states import EditTask, CreateTask
from bot.services.stt_groq import transcribe_voice, GroqAPIError
from bot.utils.deadline_parser import parse_deadline_text
from bot.utils.fsm import start_fsm_session, expire_if_needed

router = Router()


def utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_end_of_day_utc_naive(tz_name: str = config.TIMEZONE) -> datetime:
    now_local = datetime.now(ZoneInfo(tz_name))
    eod_local = now_local.replace(hour=23, minute=59, second=59, microsecond=0)
    return eod_local.astimezone(timezone.utc).replace(tzinfo=None)


def _format_deadline(task, tz_name: str = config.TIMEZONE) -> str:
    if not task.deadline:
        return "без дедлайна"
    local_dt = task.deadline.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name))
    today_local = datetime.now(ZoneInfo(tz_name)).date()
    if local_dt.date() == today_local:
        return local_dt.strftime("%H:%M")
    if local_dt.date() == today_local + timedelta(days=1):
        return f"Завтра {local_dt.strftime('%H:%M')}"
    return local_dt.strftime("%d.%m %H:%M")


async def _render_task_list(session: AsyncSession, internal_user_id: int, horizon: str, tz_name: str = config.TIMEZONE):
    tasks = await get_active_tasks(session, internal_user_id, horizon=horizon)
    label = HORIZON_LABELS.get(horizon, horizon)

    if not tasks:
        text = f"📂 <b>{label}</b>\n\nЗадач пока нет."
    else:
        lines = [f"{i}. {t.title} — {_format_deadline(t, tz_name)}" for i, t in enumerate(tasks, 1)]
        text = f"📂 <b>{label}</b>\n\n" + "\n".join(lines)

    return text, get_task_list_keyboard(tasks, horizon)


@router.message(F.text == "📂 Управление задачами")
async def manage_tasks(message: Message, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    text, kb = await _render_task_list(session, user.id, "daily", user.timezone)
    await message.answer(text, reply_markup=kb)


@router.callback_query(HorizonSwitchCallback.filter())
async def switch_horizon(callback: CallbackQuery, callback_data: HorizonSwitchCallback, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    text, kb = await _render_task_list(session, user.id, callback_data.horizon, user.timezone)
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# ➕ Добавить: текст/голос -> срок -> дедлайн
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(TaskMenuActionCallback.filter(F.action == "add"))
async def start_add_task(callback: CallbackQuery, callback_data: TaskMenuActionCallback, state: FSMContext):
    await start_fsm_session(state)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        "📝 Напиши или наговори задачу:",
        reply_markup=get_cancel_kb(),
    )
    await state.set_state(CreateTask.waiting_title)
    await callback.answer()


@router.message(CreateTask.waiting_title, F.text | F.voice)
async def add_task_title(message: Message, state: FSMContext):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Начни заново через «📂 Управление задачами».")
        return

    text = message.text
    if message.voice:
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши задачу текстом.")
            return

    if not text or not text.strip():
        await message.answer("Не расслышал задачу. Попробуй еще раз.")
        return

    await state.update_data(new_task_title=text.strip())
    await message.answer("На какой срок?", reply_markup=get_new_task_horizon_keyboard())
    await state.set_state(CreateTask.waiting_horizon)


@router.callback_query(CreateTask.waiting_horizon, NewTaskHorizonCallback.filter())
async def add_task_horizon(callback: CallbackQuery, callback_data: NewTaskHorizonCallback, state: FSMContext):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла. Начни заново.", show_alert=True)
        return
    await state.update_data(new_task_horizon=callback_data.horizon)
    await callback.message.edit_text(
        "Когда дедлайн? Можно кнопкой, а можно написать или наговорить время "
        "(например: 18:00, 1800, завтра 10, или «без» — если дедлайн не нужен).",
        reply_markup=get_deadline_kb(),
    )
    await state.set_state(CreateTask.waiting_deadline)
    await callback.answer()


async def _finish_add_task(target_message: Message, from_telegram_id: int, from_username, state: FSMContext, session: AsyncSession, deadline) -> None:
    user = await get_or_create_user(session, from_telegram_id, from_username)
    data = await state.get_data()
    title = data.get("new_task_title")
    horizon = data.get("new_task_horizon", "daily")
    if not title:
        await state.clear()
        await target_message.answer("Задача потеряна, начни заново.")
        return

    await add_task(session, user.id, title, horizon=horizon, deadline=deadline)

    source_dump_id = data.get("source_dump_id")
    if source_dump_id:
        await mark_brain_dump_processed(session, source_dump_id)

    await session.commit()
    await state.clear()

    text, kb = await _render_task_list(session, user.id, horizon, user.timezone)
    await target_message.answer(f"✅ Задача «{title}» добавлена.")
    await target_message.answer(text, reply_markup=kb)


@router.callback_query(CreateTask.waiting_deadline, DeadlineCallback.filter())
async def add_task_deadline_button(callback: CallbackQuery, callback_data: DeadlineCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла. Начни заново.", show_alert=True)
        return
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    value = callback_data.value
    deadline = None
    now = utc_now_naive()
    if value == "1h":
        deadline = now + timedelta(hours=1)
    elif value == "3h":
        deadline = now + timedelta(hours=3)
    elif value == "eod":
        deadline = local_end_of_day_utc_naive(user.timezone)
    await callback.message.edit_reply_markup(reply_markup=None)
    await _finish_add_task(callback.message, callback.from_user.id, callback.from_user.username, state, session, deadline)
    await callback.answer()


@router.message(CreateTask.waiting_deadline, F.text | F.voice)
async def add_task_deadline_freeform(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Начни заново через «📂 Управление задачами».")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    raw = message.text
    if message.voice:
        try:
            raw = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши время текстом, например 18:00.")
            return

    status, deadline = parse_deadline_text(raw or "", user.timezone)
    if status == "invalid":
        await message.answer("Не понял время 🤔 Напиши, например: 18:00, 1800 или «без».")
        return

    await _finish_add_task(message, message.from_user.id, message.from_user.username, state, session, deadline)


# ──────────────────────────────────────────────────────────────────────────
# ✏️ Изменить / 🗑 Удалить: выбор номера задачи
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(TaskMenuActionCallback.filter(F.action.in_({"edit", "delete"})))
async def start_pick_task(callback: CallbackQuery, callback_data: TaskMenuActionCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    tasks = await get_active_tasks(session, user.id, horizon=callback_data.horizon)
    if not tasks:
        await callback.answer("Задач пока нет.", show_alert=True)
        return

    verb = "изменить" if callback_data.action == "edit" else "удалить"
    lines = [f"{i}. {t.title} — {_format_deadline(t, user.timezone)}" for i, t in enumerate(tasks, 1)]
    await callback.message.edit_text(
        f"Какую задачу {verb}?\n\n" + "\n".join(lines),
        reply_markup=get_task_pick_keyboard(tasks, mode=callback_data.action),
    )
    await callback.answer()


@router.callback_query(TaskPickCallback.filter(F.mode == "edit"))
async def pick_task_to_edit(callback: CallbackQuery, callback_data: TaskPickCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id or task.is_completed:
        await callback.answer("Задача не найдена.", show_alert=True)
        return
    await callback.message.edit_text(
        f"📝 <b>{task.title}</b>\n{_format_deadline(task, user.timezone)}\n\nЧто изменить?",
        reply_markup=get_task_edit_field_keyboard(task.id),
    )
    await callback.answer()


@router.callback_query(TaskEditFieldCallback.filter())
async def start_edit_task_field(callback: CallbackQuery, callback_data: TaskEditFieldCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id or task.is_completed:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    await start_fsm_session(state)
    await state.update_data(edit_task_id=task.id)
    await callback.message.edit_reply_markup(reply_markup=None)

    if callback_data.field == "title":
        await callback.message.answer("✏️ Напиши новое название задачи:", reply_markup=get_cancel_kb())
        await state.set_state(EditTask.waiting_new_title)
    else:
        await callback.message.answer(
            "⏰ Новый дедлайн? Кнопкой, текстом (18:00, 1800, завтра 10) или голосом. «Без» — чтобы убрать дедлайн.",
            reply_markup=get_deadline_kb(),
        )
        await state.set_state(EditTask.waiting_new_deadline)
    await callback.answer()


@router.message(EditTask.waiting_new_title, F.text)
async def save_new_title(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Можешь начать заново.")
        return
    title = message.text.strip()
    if not title:
        await message.answer("Название не должно быть пустым.")
        return
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    data = await state.get_data()
    task = await get_task_by_id(session, data.get("edit_task_id"))
    if not task or task.user_id != user.id or task.is_completed:
        await state.clear()
        await message.answer("Задача не найдена.")
        return
    task.title = title
    await session.commit()
    await state.clear()
    await message.answer(f"✅ Название обновлено: «{title}»")


async def _apply_new_deadline(target_message: Message, internal_user_id: int, state: FSMContext, session: AsyncSession, deadline, tz_name: str) -> None:
    data = await state.get_data()
    task = await get_task_by_id(session, data.get("edit_task_id"))
    if not task or task.user_id != internal_user_id or task.is_completed:
        await state.clear()
        await target_message.answer("Задача не найдена.")
        return
    task.deadline = deadline
    task.reminded_24h = False
    task.reminded_2h = False
    task.overdue_notified = False
    await session.commit()
    await state.clear()
    await target_message.answer(f"✅ Дедлайн обновлен: {_format_deadline(task, tz_name)}")


@router.callback_query(EditTask.waiting_new_deadline, DeadlineCallback.filter())
async def save_new_deadline_button(callback: CallbackQuery, callback_data: DeadlineCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    value = callback_data.value
    deadline = None
    now = utc_now_naive()
    if value == "1h":
        deadline = now + timedelta(hours=1)
    elif value == "3h":
        deadline = now + timedelta(hours=3)
    elif value == "eod":
        deadline = local_end_of_day_utc_naive(user.timezone)
    await callback.message.edit_reply_markup(reply_markup=None)
    await _apply_new_deadline(callback.message, user.id, state, session, deadline, user.timezone)
    await callback.answer()


@router.message(EditTask.waiting_new_deadline, F.text | F.voice)
async def save_new_deadline_freeform(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    raw = message.text
    if message.voice:
        try:
            raw = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши время текстом.")
            return

    status, deadline = parse_deadline_text(raw or "", user.timezone)
    if status == "invalid":
        await message.answer("Не понял время 🤔 Напиши, например: 18:00, 1800 или «без».")
        return

    await _apply_new_deadline(message, user.id, state, session, deadline, user.timezone)


# ──────────────────────────────────────────────────────────────────────────
# 🗑 Удаление задачи (с подтверждением)
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(TaskPickCallback.filter(F.mode == "delete"))
async def pick_task_to_delete(callback: CallbackQuery, callback_data: TaskPickCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id:
        await callback.answer("Задача не найдена.", show_alert=True)
        return
    await callback.message.edit_text(
        f"🗑 Удалить задачу «{task.title}»? Это действие необратимо.",
        reply_markup=get_task_delete_confirm_keyboard(task.id),
    )
    await callback.answer()


@router.callback_query(TaskDeleteConfirmCallback.filter())
async def confirm_delete_task(callback: CallbackQuery, callback_data: TaskDeleteConfirmCallback, session: AsyncSession):
    if callback_data.confirm == "no":
        await callback.message.edit_text("Отменено, задача осталась на месте.")
        await callback.answer()
        return

    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    title = task.title
    await delete_task(session, task.id)
    await session.commit()
    await callback.message.edit_text(f"🗑 Задача «{title}» удалена.")
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# 🎲 Что делать?
# ──────────────────────────────────────────────────────────────────────────

@router.message(F.text == "🎲 Что делать?")
async def randomizer_task(message: Message, session: AsyncSession):
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    tasks = list(await get_active_tasks(session, user.id, horizon="daily"))
    if not tasks:
        await message.answer("🎲 Список задач пуст! Сначала добавь задачи через «📂 Управление задачами».")
        return
    with_deadline = [t for t in tasks if t.deadline is not None]
    if with_deadline:
        task = min(with_deadline, key=lambda t: t.deadline)
    else:
        import random
        task = random.choice(tasks)
    await message.answer(
        f"🎲 <b>Фокус выбран!</b>\n\n👉 <b>{task.title}</b>\n\n"
        "Забудь про остальные задачи на ближайшие 15 минут. Сделай один микро-шаг. Погнали!"
    )
