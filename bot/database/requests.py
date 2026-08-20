from typing import Optional, Sequence
from datetime import datetime, date
from sqlalchemy import select, update, delete, and_
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.models import User, Task, BrainDump, Reflection, Habit, HabitLog


async def get_or_create_user(session: AsyncSession, telegram_id: int, username: Optional[str] = None) -> User:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if not user:
        user = User(telegram_id=telegram_id, username=username)
        session.add(user)
        await session.flush()
    elif username is not None and user.username != username:
        user.username = username
    return user


async def get_user_by_id(session: AsyncSession, internal_id: int) -> Optional[User]:
    result = await session.execute(select(User).where(User.id == internal_id))
    return result.scalar_one_or_none()


async def get_user(session: AsyncSession, telegram_id: int) -> Optional[User]:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    return result.scalar_one_or_none()


async def get_all_users(session: AsyncSession) -> Sequence[User]:
    result = await session.execute(select(User))
    return result.scalars().all()


async def add_task(session: AsyncSession, user_id: int, title: str, horizon: str = "daily", deadline: Optional[datetime] = None) -> Task:
    task = Task(user_id=user_id, title=title, horizon=horizon, deadline=deadline)
    session.add(task)
    await session.flush()
    return task


async def get_active_tasks(session: AsyncSession, user_id: int, horizon: str = "daily") -> Sequence[Task]:
    result = await session.execute(
        select(Task).where(
            and_(Task.user_id == user_id, Task.is_completed.is_(False), Task.horizon == horizon)
        ).order_by(Task.created_at)
    )
    return result.scalars().all()


async def get_daily_tasks(session: AsyncSession, user_id: int) -> Sequence[Task]:
    result = await session.execute(
        select(Task).where(Task.user_id == user_id, Task.horizon == "daily").order_by(Task.created_at)
    )
    return result.scalars().all()


async def get_daily_tasks_created_between(session: AsyncSession, user_id: int, start_dt: datetime, end_dt: datetime) -> Sequence[Task]:
    """Daily-задачи, созданные в указанном локальном дне (используется для ночного штрафа по каждой невыполненной задаче)."""
    result = await session.execute(
        select(Task).where(
            and_(
                Task.user_id == user_id,
                Task.horizon == "daily",
                Task.created_at >= start_dt,
                Task.created_at < end_dt,
            )
        )
    )
    return result.scalars().all()


async def get_task_by_id(session: AsyncSession, task_id: int) -> Optional[Task]:
    result = await session.execute(select(Task).where(Task.id == task_id))
    return result.scalar_one_or_none()


async def delete_task(session: AsyncSession, task_id: int) -> bool:
    task = await get_task_by_id(session, task_id)
    if not task:
        return False
    await session.delete(task)
    await session.flush()
    return True


# ── ПЛАНИРОВАНИЕ ДНЯ (визард "🎯 Запланировать") ────────────────────────────

async def get_pickable_tasks_for_plan(session: AsyncSession, user_id: int, plan_date: date) -> Sequence[Task]:
    """
    Задачи, которые можно выбрать в слот дневного плана: недельные/месячные
    (еще не выполненные) + вчерашние daily (просроченные, не выполненные,
    еще не занявшие слот сегодняшнего плана).
    """
    result = await session.execute(
        select(Task).where(
            and_(
                Task.user_id == user_id,
                Task.is_completed.is_(False),
                Task.horizon.in_(["weekly", "monthly", "daily"]),
                (Task.plan_date.is_(None)) | (Task.plan_date != plan_date),
            )
        ).order_by(Task.created_at)
    )
    return result.scalars().all()


async def assign_task_to_plan(session: AsyncSession, task_id: int, slot: int, plan_date: date) -> Optional[Task]:
    task = await get_task_by_id(session, task_id)
    if not task:
        return None
    if task.original_horizon is None:
        task.original_horizon = task.horizon
    task.plan_slot = slot
    task.plan_date = plan_date
    task.horizon = "daily"
    await session.flush()
    return task


async def clear_plan_slot(session: AsyncSession, user_id: int, plan_date: date, slot: int) -> None:
    result = await session.execute(
        select(Task).where(
            and_(Task.user_id == user_id, Task.plan_date == plan_date, Task.plan_slot == slot)
        )
    )
    for task in result.scalars().all():
        if task.created_for_plan:
            await session.delete(task)
        else:
            task.plan_slot = None
            task.plan_date = None
            if task.original_horizon:
                task.horizon = task.original_horizon
                task.original_horizon = None
    await session.flush()


async def clear_all_plan_slots(session: AsyncSession, user_id: int, plan_date: date) -> None:
    """Снимает с плана ВСЕ задачи, ранее назначенные на этот день. Черновики,
    созданные прямо в визарде (created_for_plan=True), удаляются целиком —
    иначе брошенный при повторном /plan черновик молча попадет в ночной
    штраф как невыполненная задача. Задачи, которые существовали ДО визарда
    (выбраны через "выбрать существующую"), отвязываются от плана и
    возвращаются к своему исходному horizon (недельная/месячная не должна
    навсегда остаться "daily")."""
    result = await session.execute(
        select(Task).where(and_(Task.user_id == user_id, Task.plan_date == plan_date))
    )
    for task in result.scalars().all():
        if task.created_for_plan:
            await session.delete(task)
        else:
            task.plan_slot = None
            task.plan_date = None
            if task.original_horizon:
                task.horizon = task.original_horizon
                task.original_horizon = None
    await session.flush()


async def get_plan_tasks(session: AsyncSession, user_id: int, plan_date: date) -> Sequence[Task]:
    result = await session.execute(
        select(Task).where(
            and_(Task.user_id == user_id, Task.plan_date == plan_date, Task.plan_slot.is_not(None))
        ).order_by(Task.plan_slot)
    )
    return result.scalars().all()


async def add_brain_dump(session: AsyncSession, user_id: int, content: str) -> BrainDump:
    dump = BrainDump(user_id=user_id, content=content)
    session.add(dump)
    await session.flush()
    return dump


async def get_unprocessed_brain_dumps(session: AsyncSession, user_id: int) -> Sequence[BrainDump]:
    result = await session.execute(
        select(BrainDump).where(
            BrainDump.user_id == user_id, BrainDump.is_processed.is_(False)
        ).order_by(BrainDump.created_at)
    )
    return result.scalars().all()


async def get_brain_dump_by_id(session: AsyncSession, dump_id: int) -> Optional[BrainDump]:
    result = await session.execute(select(BrainDump).where(BrainDump.id == dump_id))
    return result.scalar_one_or_none()


async def mark_brain_dump_processed(session: AsyncSession, dump_id: int) -> None:
    await session.execute(
        update(BrainDump).where(BrainDump.id == dump_id).values(is_processed=True)
    )


async def mark_brain_dumps_processed(session: AsyncSession, user_id: int) -> None:
    await session.execute(
        update(BrainDump).where(
            and_(BrainDump.user_id == user_id, BrainDump.is_processed.is_(False))
        ).values(is_processed=True)
    )


async def get_golden_thoughts(session: AsyncSession, user_id: int) -> Sequence[BrainDump]:
    result = await session.execute(
        select(BrainDump).where(
            BrainDump.user_id == user_id, BrainDump.is_golden.is_(True)
        ).order_by(BrainDump.created_at)
    )
    return result.scalars().all()


async def update_brain_dump_content(session: AsyncSession, dump_id: int, content: str) -> Optional[BrainDump]:
    dump = await get_brain_dump_by_id(session, dump_id)
    if not dump:
        return None
    dump.content = content
    await session.flush()
    return dump


async def mark_brain_dump_golden(session: AsyncSession, dump_id: int) -> Optional[BrainDump]:
    """Мысль уходит в «Золотые идеи» и одновременно пропадает из «Банки идей»."""
    dump = await get_brain_dump_by_id(session, dump_id)
    if not dump:
        return None
    dump.is_golden = True
    dump.is_processed = True
    await session.flush()
    return dump


async def delete_brain_dump(session: AsyncSession, dump_id: int) -> bool:
    dump = await get_brain_dump_by_id(session, dump_id)
    if not dump:
        return False
    await session.delete(dump)
    await session.flush()
    return True


async def add_reflection(session: AsyncSession, user_id: int, raw_text: str, tags: Optional[str] = None, task_id: Optional[int] = None) -> Reflection:
    reflection = Reflection(user_id=user_id, raw_text=raw_text, tags=tags, task_id=task_id)
    session.add(reflection)
    await session.flush()
    return reflection



# ── HABITS ────────────────────────────────────────────────────────────────

async def create_habit(session: AsyncSession, user_id: int, title: str) -> Habit:
    habit = Habit(user_id=user_id, title=title)
    session.add(habit)
    await session.flush()
    return habit


async def get_active_habits(session: AsyncSession, user_id: int) -> Sequence[Habit]:
    result = await session.execute(
        select(Habit).where(Habit.user_id == user_id, Habit.is_active.is_(True)).order_by(Habit.id)
    )
    return result.scalars().all()


async def get_habit_by_id(session: AsyncSession, habit_id: int) -> Optional[Habit]:
    result = await session.execute(select(Habit).where(Habit.id == habit_id))
    return result.scalar_one_or_none()


async def update_habit_title(session: AsyncSession, habit_id: int, title: str) -> Optional[Habit]:
    habit = await get_habit_by_id(session, habit_id)
    if not habit:
        return None
    habit.title = title
    await session.flush()
    return habit


async def delete_habit(session: AsyncSession, habit_id: int) -> bool:
    """Удаляет привычку насовсем, вместе со всей историей отметок (habit_logs)."""
    habit = await get_habit_by_id(session, habit_id)
    if not habit:
        return False
    await session.execute(delete(HabitLog).where(HabitLog.habit_id == habit_id))
    await session.delete(habit)
    await session.flush()
    return True


async def log_habit(session: AsyncSession, habit_id: int, day: date, is_completed: bool = True) -> HabitLog:
    result = await session.execute(
        select(HabitLog).where(HabitLog.habit_id == habit_id, HabitLog.date == day)
    )
    entry = result.scalar_one_or_none()
    if entry:
        entry.is_completed = is_completed
    else:
        entry = HabitLog(habit_id=habit_id, date=day, is_completed=is_completed)
        session.add(entry)
    await session.flush()
    return entry


async def get_habit_log(session: AsyncSession, habit_id: int, day: date) -> Optional[HabitLog]:
    result = await session.execute(
        select(HabitLog).where(HabitLog.habit_id == habit_id, HabitLog.date == day)
    )
    return result.scalar_one_or_none()


async def set_habit_reminder_time(session: AsyncSession, habit_id: int, time_str: Optional[str]) -> Optional[Habit]:
    habit = await get_habit_by_id(session, habit_id)
    if not habit:
        return None
    habit.reminder_time = time_str
    habit.last_reminded_date = None
    await session.flush()
    return habit


async def set_habit_challenge(session: AsyncSession, habit_id: int, days: Optional[int]) -> Optional[Habit]:
    habit = await get_habit_by_id(session, habit_id)
    if not habit:
        return None
    habit.challenge_days = days
    await session.flush()
    return habit


async def get_timed_habits(session: AsyncSession, user_id: int) -> Sequence[Habit]:
    """Активные привычки пользователя с заданным регулярным временем (взятое обязательство)."""
    result = await session.execute(
        select(Habit).where(
            Habit.user_id == user_id, Habit.is_active.is_(True), Habit.reminder_time.is_not(None)
        )
    )
    return result.scalars().all()


async def get_all_timed_habits(session: AsyncSession) -> Sequence[Habit]:
    """Все активные привычки всех пользователей с заданным временем (для вотчдога напоминаний)."""
    result = await session.execute(
        select(Habit).where(Habit.is_active.is_(True), Habit.reminder_time.is_not(None))
    )
    return result.scalars().all()


async def mark_habit_reminded_today(session: AsyncSession, habit_id: int, day: date) -> None:
    await session.execute(
        update(Habit).where(Habit.id == habit_id).values(last_reminded_date=day)
    )
