"""
🎯 Утреннее планирование: 3 слота задач, у каждого свой мини-редактор
(написать/наговорить или выбрать существующую -> текст/дедлайн/удалить),
в конце обязательное "Закончить планирование? Да/Редактировать".

last_planned_date проставляется ТОЛЬКО на финальное "Да" — создание
задач по пути (в т.ч. через "➕ Добавить" в Управлении задачами) больше
НЕ считается планированием само по себе.

Точки входа: инлайн-кнопка "📝 Запланировать день" из утреннего пуша
(callback_data="start_daily_plan") и команда /plan для ручного повтора.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.requests import (
    get_or_create_user, add_task, get_task_by_id,
    get_pickable_tasks_for_plan, assign_task_to_plan, clear_plan_slot, clear_all_plan_slots, get_plan_tasks,
)
from bot.keyboards.inline import (
    PlanSlotActionCallback, PlanPickExistingCallback, PlanSlotEditorActionCallback,
    PlanConfirmCallback, PlanEditPickSlotCallback,
    get_plan_slot_action_kb, get_plan_pick_existing_kb, get_plan_slot_editor_kb,
    get_plan_confirm_kb, get_plan_edit_pick_kb,
    get_deadline_kb, DeadlineCallback,
)
from bot.services.stt_groq import transcribe_voice, GroqAPIError
from bot.states.fsm_states import DailyPlanning
from bot.utils.deadline_parser import parse_deadline_text
from bot.utils.fsm import start_fsm_session, expire_if_needed

router = Router()

TOTAL_SLOTS = 3


def _today_local(tz_name: str):
    return datetime.now(ZoneInfo(tz_name)).date()


def _format_deadline_short(task, tz_name: str) -> str:
    if not task.deadline:
        return "без дедлайна"
    local_dt = task.deadline.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name))
    return local_dt.strftime("%d.%m %H:%M")


# ──────────────────────────────────────────────────────────────────────────
# Точки входа
# ──────────────────────────────────────────────────────────────────────────

async def _start_wizard(target_message: Message, user, state: FSMContext, session: AsyncSession) -> None:
    # Защита от дублей: если /plan (или кнопка из пуша) запускается повторно
    # в тот же день без завершения предыдущей попытки, старые незавершенные
    # слот-назначения снимаются, чтобы не плодить "задача 1" x2 в одном плане.
    today = _today_local(user.timezone)
    await clear_all_plan_slots(session, user.id, today)
    await session.commit()

    await start_fsm_session(state)
    await state.update_data(plan_date=today.isoformat(), editing_mode=False)
    await state.set_state(DailyPlanning.slot_action)
    await state.update_data(current_slot=1)
    await target_message.answer(
        "🎯 <b>Планируем день!</b>\n\nЗадача 1 из 3 — что важнее всего сегодня сделать?",
        reply_markup=get_plan_slot_action_kb(1),
    )


@router.message(Command("plan"))
async def cmd_plan(message: Message, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    await _start_wizard(message, user, state, session)


@router.callback_query(F.data == "start_daily_plan")
async def start_plan_from_push(callback: CallbackQuery, session: AsyncSession, state: FSMContext):
    await state.clear()
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    await callback.message.edit_reply_markup(reply_markup=None)
    await _start_wizard(callback.message, user, state, session)
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# Слот: написать/наговорить ИЛИ выбрать существующую
# ──────────────────────────────────────────────────────────────────────────

@router.callback_query(DailyPlanning.slot_action, PlanSlotActionCallback.filter(F.action == "write"))
async def slot_choose_write(callback: CallbackQuery, callback_data: PlanSlotActionCallback, state: FSMContext):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла. Начни заново командой /plan.", show_alert=True)
        return
    await callback.message.edit_text(f"Задача {callback_data.slot} из {TOTAL_SLOTS} — напиши или наговори:")
    await state.set_state(DailyPlanning.waiting_title)
    await callback.answer()


@router.message(DailyPlanning.waiting_title, F.text | F.voice)
async def slot_write_title(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Начни заново командой /plan.")
        return

    text = message.text
    if message.voice:
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Напиши задачу текстом.")
            return

    title = (text or "").strip()
    if not title:
        await message.answer("Не расслышал задачу. Попробуй еще раз.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    data = await state.get_data()
    slot = data["current_slot"]
    plan_date = datetime.fromisoformat(data["plan_date"]).date()

    task = await add_task(session, user.id, title, horizon="daily")
    task.created_for_plan = True
    await assign_task_to_plan(session, task.id, slot, plan_date)
    await session.commit()

    await state.update_data(slot_task_id=task.id)
    await state.set_state(DailyPlanning.slot_editor)
    await message.answer(
        f"✅ Задача {slot}: «{title}»\n\nМожешь поправить, или идем дальше.",
        reply_markup=get_plan_slot_editor_kb(slot, is_last=(slot == TOTAL_SLOTS)),
    )


@router.callback_query(DailyPlanning.slot_action, PlanSlotActionCallback.filter(F.action == "pick"))
async def slot_choose_pick(callback: CallbackQuery, callback_data: PlanSlotActionCallback, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    plan_date = _today_local(user.timezone)
    tasks = await get_pickable_tasks_for_plan(session, user.id, plan_date)

    if not tasks:
        await callback.answer("Нет ни недельных/месячных, ни вчерашних задач на выбор.", show_alert=True)
        return

    await callback.message.edit_text(
        f"Задача {callback_data.slot} из {TOTAL_SLOTS} — выбери существующую:",
        reply_markup=get_plan_pick_existing_kb(tasks, callback_data.slot),
    )
    await callback.answer()


@router.callback_query(DailyPlanning.slot_action, PlanSlotActionCallback.filter(F.action == "back_to_menu"))
async def slot_back_to_menu(callback: CallbackQuery, callback_data: PlanSlotActionCallback):
    await callback.message.edit_text(
        f"Задача {callback_data.slot} из {TOTAL_SLOTS} — что важнее всего сегодня сделать?",
        reply_markup=get_plan_slot_action_kb(callback_data.slot),
    )
    await callback.answer()


@router.callback_query(DailyPlanning.slot_action, PlanPickExistingCallback.filter())
async def slot_pick_existing(callback: CallbackQuery, callback_data: PlanPickExistingCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла. Начни заново командой /plan.", show_alert=True)
        return

    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id or task.is_completed:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    slot = callback_data.slot
    plan_date = _today_local(user.timezone)
    await assign_task_to_plan(session, task.id, slot, plan_date)
    await session.commit()

    await state.update_data(slot_task_id=task.id)
    await state.set_state(DailyPlanning.slot_editor)
    await callback.message.edit_text(
        f"✅ Задача {slot}: «{task.title}»\n\nМожешь поправить, или идем дальше.",
        reply_markup=get_plan_slot_editor_kb(slot, is_last=(slot == TOTAL_SLOTS)),
    )
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# Редактор слота: текст / дедлайн / удалить / дальше
# ──────────────────────────────────────────────────────────────────────────

async def _current_slot_task(session: AsyncSession, state: FSMContext, internal_user_id: int):
    data = await state.get_data()
    task = await get_task_by_id(session, data.get("slot_task_id"))
    if not task or task.user_id != internal_user_id:
        return None
    return task


@router.callback_query(DailyPlanning.slot_editor, PlanSlotEditorActionCallback.filter(F.action == "text"))
async def slot_edit_text_start(callback: CallbackQuery, state: FSMContext):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    await callback.message.edit_text("Напиши новый текст задачи:")
    await state.set_state(DailyPlanning.editing_slot_title)
    await callback.answer()


@router.message(DailyPlanning.editing_slot_title, F.text)
async def slot_edit_text_save(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия истекла. Начни заново командой /plan.")
        return
    title = message.text.strip()
    if not title:
        await message.answer("Название не должно быть пустым.")
        return

    user = await get_or_create_user(session, message.from_user.id, message.from_user.username)
    task = await _current_slot_task(session, state, user.id)
    if not task:
        await state.clear()
        await message.answer("Задача не найдена.")
        return
    task.title = title
    await session.commit()

    data = await state.get_data()
    slot = data["current_slot"]
    is_last = data.get("editing_mode") or slot == TOTAL_SLOTS
    await state.set_state(DailyPlanning.slot_editor)
    await message.answer(
        f"✅ Задача {slot}: «{title}»\n\nМожешь поправить, или идем дальше.",
        reply_markup=get_plan_slot_editor_kb(slot, is_last=is_last),
    )


@router.callback_query(DailyPlanning.slot_editor, PlanSlotEditorActionCallback.filter(F.action == "deadline"))
async def slot_edit_deadline_start(callback: CallbackQuery, state: FSMContext):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    await callback.message.edit_text(
        "Новый дедлайн? Кнопкой, текстом (18:00, 1800) или голосом. «Без» — чтобы убрать.",
        reply_markup=get_deadline_kb(),
    )
    await state.set_state(DailyPlanning.editing_slot_deadline)
    await callback.answer()


async def _apply_slot_deadline(target_message: Message, state: FSMContext, session: AsyncSession, user, deadline) -> None:
    task = await _current_slot_task(session, state, user.id)
    if not task:
        await state.clear()
        await target_message.answer("Задача не найдена.")
        return
    task.deadline = deadline
    task.reminded_24h = False
    task.reminded_2h = False
    task.overdue_notified = False
    await session.commit()

    data = await state.get_data()
    slot = data["current_slot"]
    is_last = data.get("editing_mode") or slot == TOTAL_SLOTS
    await state.set_state(DailyPlanning.slot_editor)
    await target_message.answer(
        f"✅ Задача {slot}: «{task.title}» — {_format_deadline_short(task, user.timezone)}\n\nИдем дальше?",
        reply_markup=get_plan_slot_editor_kb(slot, is_last=is_last),
    )


@router.callback_query(DailyPlanning.editing_slot_deadline, DeadlineCallback.filter())
async def slot_edit_deadline_button(callback: CallbackQuery, callback_data: DeadlineCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    deadline = None
    if callback_data.value == "1h":
        deadline = now + timedelta(hours=1)
    elif callback_data.value == "3h":
        deadline = now + timedelta(hours=3)
    elif callback_data.value == "eod":
        eod_local = datetime.now(ZoneInfo(user.timezone)).replace(hour=23, minute=59, second=0, microsecond=0)
        deadline = eod_local.astimezone(timezone.utc).replace(tzinfo=None)
    await callback.message.edit_reply_markup(reply_markup=None)
    await _apply_slot_deadline(callback.message, state, session, user, deadline)
    await callback.answer()


@router.message(DailyPlanning.editing_slot_deadline, F.text | F.voice)
async def slot_edit_deadline_freeform(message: Message, state: FSMContext, session: AsyncSession):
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
    await _apply_slot_deadline(message, state, session, user, deadline)


@router.callback_query(DailyPlanning.slot_editor, PlanSlotEditorActionCallback.filter(F.action == "delete"))
async def slot_delete_task(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    data = await state.get_data()
    slot = data["current_slot"]
    plan_date = datetime.fromisoformat(data["plan_date"]).date()

    await clear_plan_slot(session, user.id, plan_date, slot)
    await session.commit()

    await state.set_state(DailyPlanning.slot_action)
    await callback.message.edit_text(
        f"Задача {slot} из {TOTAL_SLOTS} — что важнее всего сегодня сделать?",
        reply_markup=get_plan_slot_action_kb(slot),
    )
    await callback.answer("Убрано из плана")


@router.callback_query(DailyPlanning.slot_editor, PlanSlotEditorActionCallback.filter(F.action == "next"))
async def slot_next(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия истекла.", show_alert=True)
        return
    data = await state.get_data()
    slot = data["current_slot"]

    # В режиме "Редактировать" (после финального подтверждения) "Дальше"
    # всегда возвращает к экрану подтверждения, а не продолжает 1->2->3.
    if data.get("editing_mode") or slot >= TOTAL_SLOTS:
        await _show_confirm(callback.message, state, session, callback.from_user.id, callback.from_user.username, edit=True)
    else:
        next_slot = slot + 1
        await state.update_data(current_slot=next_slot)
        await state.set_state(DailyPlanning.slot_action)
        await callback.message.edit_text(
            f"Задача {next_slot} из {TOTAL_SLOTS} — что важнее всего сегодня сделать?",
            reply_markup=get_plan_slot_action_kb(next_slot),
        )
    await callback.answer()


# ──────────────────────────────────────────────────────────────────────────
# Финальное подтверждение
# ──────────────────────────────────────────────────────────────────────────

async def _show_confirm(target_message: Message, state: FSMContext, session: AsyncSession, telegram_id: int, username, edit: bool) -> None:
    user = await get_or_create_user(session, telegram_id, username)
    data = await state.get_data()
    plan_date = datetime.fromisoformat(data["plan_date"]).date()
    tasks = await get_plan_tasks(session, user.id, plan_date)

    lines = [f"{t.plan_slot}. {t.title} — {_format_deadline_short(t, user.timezone)}" for t in tasks]
    text = "🎯 <b>План на сегодня:</b>\n\n" + "\n".join(lines) + "\n\nЗакончить планирование?"

    await state.update_data(editing_mode=False)
    await state.set_state(DailyPlanning.confirm)
    if edit:
        await target_message.edit_text(text, reply_markup=get_plan_confirm_kb())
    else:
        await target_message.answer(text, reply_markup=get_plan_confirm_kb())


@router.callback_query(DailyPlanning.confirm, PlanConfirmCallback.filter(F.action == "yes"))
async def confirm_finish(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    today = _today_local(user.timezone)

    # Идемпотентность: повторный "Да" (двойной клик) не должен ломать стрик дважды.
    if user.last_planned_date == today:
        await callback.answer()
        return

    user.last_planned_date = today
    await session.commit()

    data = await state.get_data()
    plan_date = datetime.fromisoformat(data["plan_date"]).date()
    tasks = await get_plan_tasks(session, user.id, plan_date)
    lines = [f"{t.plan_slot}. {t.title} — {_format_deadline_short(t, user.timezone)}" for t in tasks]

    await state.clear()
    await callback.message.edit_text(
        "✅ <b>Планирование завершено!</b>\n\nНа сегодня:\n" + "\n".join(lines) +
        "\n\nТеперь не нужно думать обо всем сразу. Выбери одну задачу и начни. 🎯"
    )
    await callback.answer()


@router.callback_query(DailyPlanning.confirm, PlanConfirmCallback.filter(F.action == "edit"))
async def confirm_edit(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    data = await state.get_data()
    plan_date = datetime.fromisoformat(data["plan_date"]).date()
    tasks = await get_plan_tasks(session, user.id, plan_date)

    await state.update_data(editing_mode=True)
    await state.set_state(DailyPlanning.review_pick_slot)
    await callback.message.edit_text("Какую задачу поправить?", reply_markup=get_plan_edit_pick_kb(tasks))
    await callback.answer()


@router.callback_query(DailyPlanning.review_pick_slot, PlanEditPickSlotCallback.filter())
async def review_pick_slot(callback: CallbackQuery, callback_data: PlanEditPickSlotCallback, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
    data = await state.get_data()
    plan_date = datetime.fromisoformat(data["plan_date"]).date()
    tasks = await get_plan_tasks(session, user.id, plan_date)
    task = next((t for t in tasks if t.plan_slot == callback_data.slot), None)
    if not task:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    await state.update_data(current_slot=callback_data.slot, slot_task_id=task.id, editing_mode=True)
    await state.set_state(DailyPlanning.slot_editor)
    await callback.message.edit_text(
        f"📝 Задача {callback_data.slot}: «{task.title}» — {_format_deadline_short(task, user.timezone)}\n\nЧто поправить?",
        reply_markup=get_plan_slot_editor_kb(callback_data.slot, is_last=True),
    )
    await callback.answer()


@router.callback_query(DailyPlanning.confirm, PlanConfirmCallback.filter(F.action == "back"))
async def confirm_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    await _show_confirm(callback.message, state, session, callback.from_user.id, callback.from_user.username, edit=True)
    await callback.answer()
