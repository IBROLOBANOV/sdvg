"""
Персональные часовые пояса (см. user.timezone): вместо пяти отдельных
cron-джобов на глобальном config.TIMEZONE — один общий тик раз в минуту,
который для КАЖДОГО пользователя считает его локальное время и решает,
пора ли слать утренний/вечерний пуш, ночной сброс, недельный/месячный
рекап. "last_*_date" поля на User защищают от повторного срабатывания
внутри одной и той же минуты пользователя (и от пропуска, если тик
почему-то не попал ровно в нужную минуту — тогда следующий тик все равно
сработает, пока дата не совпадет).
"""
import logging
from datetime import datetime, timezone, timedelta, date as date_cls
from zoneinfo import ZoneInfo
from bot.config import config
from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from bot.database.models import User, Task, Habit, HabitLog, Reflection
from bot.database.requests import get_all_timed_habits, get_habit_log, mark_habit_reminded_today, get_daily_tasks_created_between, get_user_by_id
from bot.services.gamification_engine import (
    take_damage, increment_habit_streak, reset_habit_streak,
    increment_task_streak, reset_task_streak, reset_reflection_streak,
    BASE_HP,
)


def utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_day_bounds_utc_naive(day: date_cls, tz_name: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    start_local = datetime(day.year, day.month, day.day, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return (
        start_local.astimezone(timezone.utc).replace(tzinfo=None),
        end_local.astimezone(timezone.utc).replace(tzinfo=None),
    )


def _is_last_day_of_month(d: date_cls) -> bool:
    return (d + timedelta(days=1)).month != d.month


async def setup_scheduler(scheduler, bot: Bot, session_pool: async_sessionmaker):
    scheduler.add_job(personal_time_tick, "interval", minutes=1, args=[bot, session_pool], id="personal_time_tick", replace_existing=True)
    scheduler.add_job(deadlines_watchdog, "interval", minutes=10, args=[bot, session_pool], id="deadlines_watchdog", replace_existing=True)
    scheduler.add_job(habit_reminders_watchdog, "interval", minutes=10, args=[bot, session_pool], id="habit_reminders_watchdog", replace_existing=True)


# ──────────────────────────────────────────────────────────────────────────
# Единый поминутный тик по персональному времени каждого пользователя
# ──────────────────────────────────────────────────────────────────────────

async def personal_time_tick(bot: Bot, session_pool: async_sessionmaker):
    async with session_pool() as session:
        users = (await session.execute(select(User))).scalars().all()

        for user in users:
            try:
                await _process_user_tick(bot, session, user)
            except Exception:
                # Один недоступный пользователь (заблокировал бота, удалил
                # аккаунт и т.п.) не должен ронять тик для ВСЕХ остальных.
                # Без этой изоляции одно необработанное исключение внутри
                # take_damage()/send_message() прерывало бы весь цикл до
                # session.commit() — то есть НИ ОДИН пользователь в этом
                # прогоне не получал бы обновлений, и так на каждом
                # следующем тике заново, бесконечно.
                logging.exception("personal_time_tick: сбой обработки пользователя %s", user.telegram_id)

        await session.commit()


async def _process_user_tick(bot: Bot, session, user: User) -> None:
    try:
        tz = ZoneInfo(user.timezone or config.TIMEZONE)
    except Exception:
        tz = ZoneInfo(config.TIMEZONE)
    now_local = datetime.now(tz)
    today_local = now_local.date()

    if now_local.hour == 9 and now_local.minute == 0 and user.last_morning_push_date != today_local:
        await _send_morning_push(bot, user)
        user.last_morning_push_date = today_local

    if now_local.hour == 21 and now_local.minute == 0 and user.last_evening_push_date != today_local:
        await _send_evening_push(bot, user)
        user.last_evening_push_date = today_local

    if now_local.hour == 0 and now_local.minute == 0 and user.last_midnight_reset_date != today_local:
        await _run_midnight_reset_for_user(bot, session, user, today_local, tz)
        user.last_midnight_reset_date = today_local

    if now_local.weekday() == 6 and now_local.hour == 18 and now_local.minute == 0 and user.last_weekly_recap_date != today_local:
        await _run_weekly_recap_for_user(bot, user)
        user.last_weekly_recap_date = today_local

    if _is_last_day_of_month(today_local) and now_local.hour == 19 and now_local.minute == 0 and user.last_monthly_recap_date != today_local:
        await _run_monthly_recap_for_user(bot, session, user, tz)
        user.last_monthly_recap_date = today_local


async def _send_morning_push(bot: Bot, user: User) -> None:
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📝 Запланировать день", callback_data="start_daily_plan")
    ]])
    try:
        await bot.send_message(
            user.telegram_id,
            "🌅 Доброе утро! Запланируем три главные задачи на сегодня?",
            reply_markup=kb,
        )
    except Exception:
        logging.exception("Утренний пуш не отправлен: %s", user.telegram_id)


async def _send_evening_push(bot: Bot, user: User) -> None:
    try:
        await bot.send_message(user.telegram_id, "🌙 День подходит к концу. Нажми «📝 Вечерняя рефлексия».")
    except Exception:
        logging.exception("Вечерний пуш не отправлен: %s", user.telegram_id)


async def _run_midnight_reset_for_user(bot: Bot, session, user: User, today_local: date_cls, tz: ZoneInfo) -> None:
    """
    Построчный штраф за пропуски (см. документацию в предыдущей версии):
    -1 HP за пропуск планирования / рефлексии / КАЖДУЮ невыполненную
    daily-задачу / КАЖДУЮ пропущенную привычку с заданным временем.
    Recovery Mode отключает всё целиком. take_damage() возвращает True,
    если сработал trigger_death — тогда дальнейшие проверки для этого
    пользователя в этом прогоне прекращаются.
    """
    user.daily_postpones_used = 0
    if user.is_recovery_mode:
        return

    yesterday = today_local - timedelta(days=1)
    day_start, day_end = local_day_bounds_utc_naive(yesterday, user.timezone)
    died = False

    if user.last_planned_date != yesterday:
        died = await take_damage(user, session, bot, 1, "Пропуск утреннего планирования")

    if not died and user.last_reflected_date != yesterday:
        died = await take_damage(user, session, bot, 1, "Пропуск вечерней рефлексии")
        if not died:
            await reset_reflection_streak(user)

    if not died:
        daily_tasks = await get_daily_tasks_created_between(session, user.id, day_start, day_end)
        if daily_tasks:
            all_tasks_done = True
            for task in daily_tasks:
                if died:
                    all_tasks_done = False
                    break
                if not task.is_completed:
                    all_tasks_done = False
                    died = await take_damage(user, session, bot, 1, f"Задача не выполнена: «{task.title}»")
            if not died:
                if all_tasks_done:
                    await increment_task_streak(user)
                else:
                    await reset_task_streak(user)

    if not died:
        timed_habits = (await session.execute(
            select(Habit).where(
                Habit.user_id == user.id,
                Habit.is_active.is_(True),
                Habit.reminder_time.is_not(None),
            )
        )).scalars().all()

        for habit in timed_habits:
            if died:
                break
            log = await get_habit_log(session, habit.id, yesterday)
            if log and log.is_completed:
                await increment_habit_streak(habit)
            else:
                await reset_habit_streak(habit)
                died = await take_damage(user, session, bot, 1, f"Привычка не выполнена: «{habit.title}»")


async def _run_weekly_recap_for_user(bot: Bot, user: User) -> None:
    if user.is_recovery_mode:
        text = "📊 Итоги недели! Режим восстановления активен — HP не меняю. Береги ресурс. 🫂"
    else:
        if user.hp < BASE_HP:
            user.hp = BASE_HP
        text = f"📊 Итоги недели! Твое здоровье: {user.hp}/6. Пора запланировать следующую неделю!"
    try:
        await bot.send_message(user.telegram_id, text)
    except Exception:
        logging.exception("Weekly recap не отправлен: %s", user.telegram_id)


async def _run_monthly_recap_for_user(bot: Bot, session, user: User, tz: ZoneInfo) -> None:
    from collections import Counter

    now_local = datetime.now(tz)
    month_start = now_local.date().replace(day=1)
    month_start_dt = datetime(month_start.year, month_start.month, month_start.day)

    reflections = (await session.execute(
        select(Reflection).where(
            Reflection.user_id == user.id,
            Reflection.created_at >= month_start_dt,
        )
    )).scalars().all()
    tag_counter: Counter[str] = Counter()
    for r in reflections:
        if r.tags:
            tag_counter.update(r.tags.split())
    top_tags = ", ".join(t for t, _ in tag_counter.most_common(3)) or "—"

    try:
        await bot.send_message(
            user.telegram_id,
            "📅 <b>Итоги месяца!</b>\n\n"
            f"🔥 Рекорд стрика задач: <b>{user.task_max_streak} дней</b>\n"
            f"📝 Рекорд стрика рефлексии: <b>{user.reflection_max_streak} дней</b>\n"
            f"Рефлексий за месяц: {len(reflections)}\n"
            f"Частые теги: {top_tags}\n\n"
            "Составим цели на новый месяц?",
        )
    except Exception:
        logging.exception("Monthly recap failed: %s", user.telegram_id)


# ──────────────────────────────────────────────────────────────────────────
# Вотчдоги (раз в 10 минут, не завязаны на конкретную минуту дня)
# ──────────────────────────────────────────────────────────────────────────

async def deadlines_watchdog(bot: Bot, session_pool: async_sessionmaker):
    """
    Раз в 10 минут: предупреждения за 24ч и за 2ч до дедлайна, плюс разовое
    уведомление сразу в момент, когда дедлайн прошел, а задача не закрыта
    (без списания HP здесь — сам штраф начисляется в ночном ресете).

    task.user_id теперь внутренний PK, а не telegram_id — при отправке
    пуша обязательно резолвим User, чтобы получить telegram_id.
    """
    async with session_pool() as session:
        now = utc_now_naive()
        tasks = (await session.execute(
            select(Task).where(Task.is_completed.is_(False), Task.deadline.is_not(None))
        )).scalars().all()

        user_cache: dict[int, User | None] = {}

        for task in tasks:
            if task.user_id not in user_cache:
                user_cache[task.user_id] = await get_user_by_id(session, task.user_id)
            owner = user_cache[task.user_id]
            if not owner:
                continue

            delta = task.deadline - now
            hours_left = delta.total_seconds() / 3600
            lead_time_hours = (task.deadline - task.created_at.replace(tzinfo=None)).total_seconds() / 3600
            try:
                if hours_left <= 0 and not task.overdue_notified:
                    await bot.send_message(
                        owner.telegram_id,
                        f"⏰ Дедлайн прошел: <b>{task.title}</b>. Если не отметишь выполнение, "
                        "сегодня в полночь это отразится на здоровье.",
                    )
                    task.overdue_notified = True
                elif 0 < hours_left <= 2 and not task.reminded_2h:
                    await bot.send_message(owner.telegram_id, f"🔥 Внимание! Осталось 2 часа до дедлайна: <b>{task.title}</b>")
                    task.reminded_2h = True
                elif 2 < hours_left <= 24 and not task.reminded_24h and lead_time_hours > 24:
                    await bot.send_message(owner.telegram_id, f"⚠️ Дедлайн через 24 часа по задаче: <b>{task.title}</b>")
                    task.reminded_24h = True
            except Exception:
                logging.exception("Не удалось отправить deadline-пуш: task=%s", task.id)
        await session.commit()


async def habit_reminders_watchdog(bot: Bot, session_pool: async_sessionmaker):
    """Раз в 10 минут: напоминание о привычках с заданным регулярным временем (в личном часовом поясе владельца), если время наступило и привычка сегодня еще не отмечена."""
    async with session_pool() as session:
        habits = await get_all_timed_habits(session)
        user_cache: dict[int, User | None] = {}

        for habit in habits:
            if habit.user_id not in user_cache:
                user_cache[habit.user_id] = await get_user_by_id(session, habit.user_id)
            owner = user_cache[habit.user_id]
            if not owner:
                continue

            try:
                tz = ZoneInfo(owner.timezone or config.TIMEZONE)
            except Exception:
                tz = ZoneInfo(config.TIMEZONE)
            today = datetime.now(tz).date()

            if habit.last_reminded_date == today:
                continue
            try:
                hour, minute = map(int, habit.reminder_time.split(":"))
            except (ValueError, AttributeError):
                continue

            now_local = datetime.now(tz)
            reminder_dt = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if now_local < reminder_dt:
                continue

            log = await get_habit_log(session, habit.id, today)
            if log and log.is_completed:
                continue

            try:
                await bot.send_message(
                    owner.telegram_id,
                    f"⏰ Время для привычки: <b>{habit.title}</b>. Отметь в «🧘 Трекер привычек», когда сделаешь.",
                )
                await mark_habit_reminded_today(session, habit.id, today)
            except Exception:
                logging.exception("Не удалось отправить habit-пуш: habit=%s", habit.id)
        await session.commit()
