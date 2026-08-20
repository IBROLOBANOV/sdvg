"""
🍅 Спринт по задаче.

Выбор срока (Сегодня/Неделя/Месяц) -> выбор задачи -> выбор длительности
(15/30/45 мин) -> активный спринт с кнопкой "Стоп" (плюс автозавершение
по таймеру фоновой asyncio-задачей) -> "Удалось выполнить?" [Да/Нет] ->
при "Нет" — новый срок тем же гибким парсером дедлайна, что и везде.

⚠️ Архитектурное решение: таймер живет как обычная asyncio-задача
(asyncio.create_task + sleep), а НЕ через APScheduler. В отличие от
дедлайн-напоминаний (которым важно пережить рестарт контейнера в течение
дней), спринт — короткая (15-45 мин) сессия, пользователь всё это время
активно сидит в чате. Если бот перезапустится посреди спринта — это
крайний случай, которым можно пренебречь ради простоты; APScheduler
здесь был бы избыточен.

Защита от двойного срабатывания (ручной "Стоп" + истечение таймера
одновременно): при старте спринта генерируется одноразовый sprint_token,
сохраняется в FSMContext. Фоновая задача, проснувшись, сверяет токен и
текущее состояние FSM — если пользователь уже остановил спринт вручную
(состояние изменилось / токен не совпадает), просто ничего не делает.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.filters.callback_data import CallbackData
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.base import async_session
from bot.database.requests import get_active_tasks, get_task_by_id, get_or_create_user
from bot.handlers.tasks import utc_now_naive, local_end_of_day_utc_naive, _format_deadline
from bot.keyboards.inline import get_deadline_kb, DeadlineCallback
from bot.services.gamification_engine import add_hp
from bot.services.stt_groq import transcribe_voice, GroqAPIError
from bot.states.fsm_states import TaskSprint
from bot.utils.deadline_parser import parse_deadline_text
from bot.utils.fsm import start_fsm_session, expire_if_needed
from bot.config import config

router = Router()

# Держим ссылки на фоновые задачи спринтов явно: без этого asyncio.create_task()
# отдаёт объект, на который никто не ссылается, и по спецификации event loop
# хранит только слабую ссылку — задача может быть собрана GC ещё ДО того,
# как отработает 15-45-минутный sleep, и автозавершение спринта молча не
# сработает. https://docs.python.org/3/library/asyncio-task.html#asyncio.create_task
_background_sprint_tasks: set[asyncio.Task] = set()


def _spawn_tracked(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background_sprint_tasks.add(task)
    task.add_done_callback(_background_sprint_tasks.discard)
    return task


HORIZON_LABELS = {"daily": "Сегодня", "weekly": "Неделя", "monthly": "Месяц"}


class SprintHorizonCallback(CallbackData, prefix="sprint_horizon"):
    horizon: str


class SprintTaskPickCallback(CallbackData, prefix="sprint_task_pick"):
    task_id: int


class SprintDurationCallback(CallbackData, prefix="sprint_duration"):
    task_id: int
    minutes: int


class SprintStopCallback(CallbackData, prefix="sprint_stop"):
    task_id: int


class SprintResultCallback(CallbackData, prefix="sprint_result"):
    task_id: int
    done: str  # yes | no


def _horizon_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🟢 Сегодня", callback_data=SprintHorizonCallback(horizon="daily").pack()),
        InlineKeyboardButton(text="Неделя", callback_data=SprintHorizonCallback(horizon="weekly").pack()),
        InlineKeyboardButton(text="Месяц", callback_data=SprintHorizonCallback(horizon="monthly").pack()),
    ]])


# ──────────────────────────────────────────────────────────────────────────
# Шаг 1-2: выбор срока -> выбор задачи
# ──────────────────────────────────────────────────────────────────────────

@router.message(F.text == "🍅 Спринт")
async def start_sprint_menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("🍅 Спринт по задаче — выбери срок:", reply_markup=_horizon_kb())


@router.callback_query(SprintHorizonCallback.filter())
async def sprint_pick_horizon(callback: CallbackQuery, callback_data: SprintHorizonCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    tasks = await get_active_tasks(session, user.id, horizon=callback_data.horizon)
    label = HORIZON_LABELS.get(callback_data.horizon, callback_data.horizon)

    if not tasks:
        await callback.answer(f"Задач «{label}» нет.", show_alert=True)
        return

    rows = [
        [InlineKeyboardButton(text=f"{i}. {t.title[:40]}", callback_data=SprintTaskPickCallback(task_id=t.id).pack())]
        for i, t in enumerate(tasks, 1)
    ]
    await callback.message.edit_text(f"🍅 Задачи «{label}» — над чем спринт?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# Шаг 3: выбор длительности
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(SprintTaskPickCallback.filter())
async def sprint_pick_task(callback: CallbackQuery, callback_data: SprintTaskPickCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id or task.is_completed:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="15 минут", callback_data=SprintDurationCallback(task_id=task.id, minutes=15).pack()),
        InlineKeyboardButton(text="30 минут", callback_data=SprintDurationCallback(task_id=task.id, minutes=30).pack()),
        InlineKeyboardButton(text="45 минут", callback_data=SprintDurationCallback(task_id=task.id, minutes=45).pack()),
    ]])
    await callback.message.edit_text(f"🍅 «{task.title}»\n\nНа сколько минут спринт?", reply_markup=kb)
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# Шаг 4: старт таймера
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(SprintDurationCallback.filter())
async def sprint_start(callback: CallbackQuery, callback_data: SprintDurationCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id or task.is_completed:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    token = uuid.uuid4().hex
    await state.set_state(TaskSprint.running)
    await state.update_data(sprint_task_id=task.id, sprint_token=token)

    stop_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⏹ Стоп", callback_data=SprintStopCallback(task_id=task.id).pack())
    ]])
    await callback.message.edit_text(
        f"🍅 Спринт начат: «{task.title}»\nВремя: {callback_data.minutes} минут.\n\n"
        "Полный фокус — забудь про остальное на это время. 🎯",
        reply_markup=stop_kb,
    )
    await callback.answer()

    _spawn_tracked(_auto_finish_sprint(
        bot=callback.bot,
        chat_id=callback.message.chat.id,
        user_id=callback.from_user.id,
        task_id=task.id,
        token=token,
        minutes=callback_data.minutes,
        fsm_storage=state.storage,
    ))


async def _auto_finish_sprint(bot, chat_id: int, user_id: int, task_id: int, token: str, minutes: int, fsm_storage) -> None:
    await asyncio.sleep(minutes * 60)
    key = StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=user_id)
    fsm = FSMContext(storage=fsm_storage, key=key)
    data = await fsm.get_data()
    current_state = await fsm.get_state()
    if current_state != TaskSprint.running.state or data.get("sprint_token") != token:
        return  # уже остановлен вручную / сценарий сменился
    await _ask_sprint_result(bot, chat_id, task_id)


async def _ask_sprint_result(bot, chat_id: int, task_id: int) -> None:
    async with async_session() as session:
        task = await get_task_by_id(session, task_id)
    title = task.title if task else "задача"
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да", callback_data=SprintResultCallback(task_id=task_id, done="yes").pack()),
        InlineKeyboardButton(text="❌ Нет", callback_data=SprintResultCallback(task_id=task_id, done="no").pack()),
    ]])
    await bot.send_message(chat_id, f"⏰ Время вышло! Удалось выполнить «{title}»?", reply_markup=kb)


# ──────────────────────────────────────────────────────────────────────────
# Ручной "Стоп"
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(TaskSprint.running, SprintStopCallback.filter())
async def sprint_manual_stop(callback: CallbackQuery, callback_data: SprintStopCallback, state: FSMContext):
    data = await state.get_data()
    if data.get("sprint_task_id") != callback_data.task_id:
        await callback.answer()
        return

    # Меняем токен, чтобы отложенная автозадача (если проснется чуть позже) не задвоила вопрос.
    await state.update_data(sprint_token=None)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Спринт остановлен")
    await _ask_sprint_result(callback.bot, callback.message.chat.id, callback_data.task_id)


# ──────────────────────────────────────────────────────────────────────────
# "Удалось выполнить?"
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(SprintResultCallback.filter())
async def sprint_result(callback: CallbackQuery, callback_data: SprintResultCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id:
        await callback.answer("Задача не найдена.", show_alert=True)
        await state.clear()
        return

    if callback_data.done == "yes":
        task.is_completed = True
        task.completed_at = utc_now_naive()
        on_time = task.deadline is not None and task.completed_at <= task.deadline
        if on_time:
            await add_hp(user, 1)
            text = f"✅ Отлично! «{task.title}» выполнена. +1 HP (HP: {user.hp}/6)"
        else:
            text = f"✅ Отлично! «{task.title}» выполнена."
        await session.commit()
        await callback.message.edit_text(text)
        await state.clear()
        await callback.answer()
        return

    # "Нет" -> просим выбрать новый срок, сценарий на этом завершится.
    await start_fsm_session(state)
    await state.set_state(TaskSprint.waiting_reschedule)
    await state.update_data(reschedule_task_id=task.id)
    await callback.message.edit_text(
        f"Не беда. Когда вернемся к «{task.title}»?\n\n"
        "Кнопкой, текстом (18:00, 1800, завтра 10) или голосом.",
        reply_markup=get_deadline_kb(),
    )
    await callback.answer()


def _resolve_button_deadline(value: str, tz_name: str):
    if value == "1h":
        return utc_now_naive() + timedelta(hours=1)
    if value == "3h":
        return utc_now_naive() + timedelta(hours=3)
    if value == "eod":
        return local_end_of_day_utc_naive(tz_name)
    return None


async def _finish_reschedule(target_message: Message, internal_user_id: int, tz_name: str, state: FSMContext, session: AsyncSession, deadline) -> None:
    data = await state.get_data()
    task = await get_task_by_id(session, data.get("reschedule_task_id"))
    await state.clear()
    if not task or task.user_id != internal_user_id:
        await target_message.answer("Задача не найдена.")
        return

    task.deadline = deadline
    task.reminded_24h = False
    task.reminded_2h = False
    task.overdue_notified = False
    await session.commit()

    await target_message.answer(f"✅ Сохранил «{task.title}» на новое время: {_format_deadline(task, tz_name)}. Сценарий завершен.")


@router.callback_query(TaskSprint.waiting_reschedule, DeadlineCallback.filter())
async def sprint_reschedule_button(callback: CallbackQuery, callback_data: DeadlineCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    deadline = _resolve_button_deadline(callback_data.value, user.timezone)
    await callback.message.edit_reply_markup(reply_markup=None)
    await _finish_reschedule(callback.message, user.id, user.timezone, state, session, deadline)
    await callback.answer()


@router.message(TaskSprint.waiting_reschedule, F.text | F.voice)
async def sprint_reschedule_freeform(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла.")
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
        await message.answer("Не понял время 🤔 Напиши, например: 18:00, 1800, завтра 10 или «без».")
        return

    await _finish_reschedule(message, user.id, user.timezone, state, session, deadline)
