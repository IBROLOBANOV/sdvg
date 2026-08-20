from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import config
from bot.states.fsm_states import EveningReflection
from bot.database.requests import get_or_create_user, get_daily_tasks, get_task_by_id, add_reflection
from bot.keyboards.inline import TaskStatusCallback, MicroRefCallback, get_cancel_kb
from bot.services.gamification_engine import add_hp, increment_reflection_streak, FREE_DAILY_POSTPONES
from bot.services.stt_groq import transcribe_voice, GroqAPIError
from bot.utils.fsm import start_fsm_session, expire_if_needed

router = Router()
MAX_VOICE_SECONDS = 60


def utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_today(tz_name: str = config.TIMEZONE) -> datetime.date:
    return datetime.now(ZoneInfo(tz_name)).date()


async def ask_general_reflection(message: Message, state: FSMContext):
    await message.answer(
        "Супер. А теперь общие итоги дня. Запиши одним голосовым или текстом ответы:\n"
        "1. <b>MVP</b> — главная победа\n"
        "2. <b>Где слил энергию?</b>\n"
        "3. <b>Spawn point</b> — первое действие на завтра\n\n"
        "Можно написать /cancel, если хочешь выйти.",
        reply_markup=get_cancel_kb(),
    )
    await state.set_state(EveningReflection.general_reflection)


async def ask_micro_reflection(message: Message, state: FSMContext, task_id: int):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎙 Отрефлексировать", callback_data=MicroRefCallback(action="record", task_id=task_id).pack()),
         InlineKeyboardButton(text="⏩ Пропустить", callback_data=MicroRefCallback(action="skip", task_id=task_id).pack())],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")],
    ])
    await message.answer("Хочешь оставить пару слов по этой задаче?", reply_markup=kb)


@router.message(F.text == "📝 Вечерняя рефлексия")
async def start_reflection(message: Message, state: FSMContext, session: AsyncSession):
    user = await get_or_create_user(session, message.from_user.id)
    await start_fsm_session(state)
    tasks = await get_daily_tasks(session, user.id)
    if not tasks:
        await ask_general_reflection(message, state)
        return
    await state.update_data(task_ids=[t.id for t in tasks], current_index=0)
    await message.answer("🌙 Начинаем вечернюю рефлексию. Пройдемся по задачам дня.")
    await ask_next_task(message, state, session)


async def ask_next_task(message: Message, state: FSMContext, session: AsyncSession):
    data = await state.get_data()
    task_ids = data.get("task_ids", [])
    index = data.get("current_index", 0)
    if index >= len(task_ids):
        await ask_general_reflection(message, state)
        return
    task = await get_task_by_id(session, task_ids[index])
    if not task:
        await state.update_data(current_index=index + 1)
        await ask_next_task(message, state, session)
        return
    if task.is_completed:
        await state.update_data(current_ref_task_id=task.id)
        await ask_micro_reflection(message, state, task.id)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Выполнено", callback_data=TaskStatusCallback(action="complete", task_id=task.id).pack()),
         InlineKeyboardButton(text="➡️ Перенести", callback_data=TaskStatusCallback(action="postpone", task_id=task.id).pack()),
         InlineKeyboardButton(text="❌ Отменить", callback_data=TaskStatusCallback(action="cancel", task_id=task.id).pack())],
        [InlineKeyboardButton(text="❌ Выйти", callback_data="fsm_cancel")],
    ])
    await message.answer(f"Что с задачей: <b>{task.title}</b>?", reply_markup=kb)
    await state.set_state(EveningReflection.task_review)


@router.callback_query(EveningReflection.task_review, TaskStatusCallback.filter())
async def process_task_status(callback: CallbackQuery, callback_data: TaskStatusCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия рефлексии истекла. Начни заново.", show_alert=True)
        return
    user = await get_or_create_user(session, callback.from_user.id)
    task = await get_task_by_id(session, callback_data.task_id)
    if not task or task.user_id != user.id:
        await callback.answer("Задача не найдена.", show_alert=True)
        return
    if callback_data.action == "complete":
        task.is_completed = True
        task.completed_at = utc_now_naive()
        on_time = task.deadline is not None and task.completed_at <= task.deadline
        if on_time:
            await add_hp(user, 1)
            text = f"✅ Выполнено до дедлайна! +1 HP. HP: {user.hp}/6"
        else:
            text = "✅ Задача выполнена!"
    elif callback_data.action == "postpone":
        from bot.services.gamification_engine import take_damage
        task.deadline = (task.deadline or utc_now_naive()) + timedelta(days=1)
        task.postpone_count += 1
        task.reminded_24h = False
        task.reminded_2h = False
        task.overdue_notified = False
        if user.is_recovery_mode:
            text = "➡️ Задача перенесена на завтра (режим восстановления — бесплатно)."
        elif user.daily_postpones_used < FREE_DAILY_POSTPONES:
            user.daily_postpones_used += 1
            text = f"➡️ Задача перенесена бесплатно ({user.daily_postpones_used}/{FREE_DAILY_POSTPONES})."
        else:
            await take_damage(user, session, callback.bot, 1, "Исчерпан лимит переносов на день")
            text = "➡️ Задача перенесена (-1 HP)."
    else:
        task.horizon = "cancelled"
        text = "❌ Задача отменена на сегодня."
    await session.commit()
    await callback.message.edit_text(text)
    await state.update_data(current_ref_task_id=task.id)
    await ask_micro_reflection(callback.message, state, task.id)


@router.callback_query(MicroRefCallback.filter())
async def process_micro_ref_choice(callback: CallbackQuery, callback_data: MicroRefCallback, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await callback.answer("⏳ Сессия рефлексии истекла. Начни заново.", show_alert=True)
        return
    if callback_data.action == "record":
        await state.update_data(current_ref_task_id=callback_data.task_id)
        await callback.message.edit_text("Жду микро-рефлексию (текст или голос)...")
        await state.set_state(EveningReflection.micro_reflection)
        return
    data = await state.get_data()
    await state.update_data(current_index=data.get("current_index", 0) + 1)
    await callback.message.edit_reply_markup(reply_markup=None)
    await ask_next_task(callback.message, state, session)


@router.message(EveningReflection.micro_reflection, F.text | F.voice)
async def save_micro_reflection(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия рефлексии истекла. Нажми «📝 Вечерняя рефлексия», чтобы начать заново.")
        return
    if message.voice and message.voice.duration > MAX_VOICE_SECONDS:
        await message.answer("⏳ Максимальная длина голосового — 60 секунд.")
        return
    user = await get_or_create_user(session, message.from_user.id)
    data = await state.get_data()
    text = message.text
    if message.voice:
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Попробуй еще раз или напиши текстом.")
            return
    if not text or not text.strip():
        return
    await add_reflection(session, user.id, text.strip(), task_id=data.get("current_ref_task_id"), tags="#микрорефлексия")
    await session.commit()
    await message.answer("💾 Микро-рефлексия сохранена!")
    await state.update_data(current_index=data.get("current_index", 0) + 1)
    await ask_next_task(message, state, session)


@router.message(EveningReflection.general_reflection, F.text | F.voice)
async def save_general_reflection(message: Message, state: FSMContext, session: AsyncSession):
    if await expire_if_needed(state):
        await message.answer("⏳ Сессия рефлексии истекла. Нажми «📝 Вечерняя рефлексия», чтобы начать заново.")
        return
    if message.voice and message.voice.duration > MAX_VOICE_SECONDS:
        await message.answer("⏳ Максимальная длина голосового — 60 секунд.")
        return
    user = await get_or_create_user(session, message.from_user.id)
    text = message.text
    if message.voice:
        try:
            text = await transcribe_voice(message.bot, message.voice.file_id)
        except GroqAPIError:
            await message.answer("⚠️ Не удалось распознать голос. Попробуй еще раз или напиши текстом.")
            return
    if not text or not text.strip():
        return
    date_tag = datetime.now(ZoneInfo(user.timezone)).strftime("#%d_%m_%Y")
    await add_reflection(session, user.id, text.strip(), tags=f"#рефлексия {date_tag}")
    already_reflected_today = user.last_reflected_date == local_today(user.timezone)
    if not already_reflected_today:
        await increment_reflection_streak(user)
        user.last_reflected_date = local_today(user.timezone)
    await session.commit()
    await message.answer(f"✅ Рефлексия сохранена! Стрик рефлексии: <b>{user.reflection_streak} дней</b>. Отдыхай, ты молодец! 🫂")
    await state.clear()
