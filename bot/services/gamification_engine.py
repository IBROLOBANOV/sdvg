from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.models import User, Habit


async def _safe_send(bot: Bot, chat_id: int, text: str) -> None:
    """
    take_damage/trigger_death вызываются и из live-хэндлеров (например,
    при исчерпании лимита переносов), и из планировщика. Если отправка
    сообщения падает (пользователь заблокировал бота, сетевой сбой и
    т.п.), это не должно рушить остальную логику: HP/стрики уже честно
    изменены в объекте User и попадут в БД при обычном session.commit()
    вызывающего кода — теряется только уведомление, не факт события.
    """
    try:
        await bot.send_message(chat_id, text)
    except Exception:
        import logging
        logging.exception("Не удалось отправить сообщение о HP/стрике: chat_id=%s", chat_id)

BASE_HP = 3
MAX_HP = 6
FREE_DAILY_POSTPONES = 1


async def add_hp(user: User, amount: int = 1) -> int:
    if not user.is_recovery_mode:
        user.hp = min(user.hp + amount, MAX_HP)
    return user.hp


async def take_damage(user: User, session: AsyncSession, bot: Bot, amount: int = 1, reason: str = "") -> bool:
    """Возвращает True, если этим вызовом сработал trigger_death (HP дошло до 0).
    Вызывающий код должен прекратить дальнейшие проверки урона для этого
    пользователя в текущем прогоне, если вернулось True — иначе HP,
    который trigger_death уже восстановил до BASE_HP, будет откушен
    повторно в этом же цикле."""
    if user.is_recovery_mode:
        return False
    user.hp = max(0, user.hp - amount)
    if user.hp > 0:
        await _safe_send(bot, user.telegram_id, f"💔 Получен урон: {reason}. Осталось HP: {user.hp}/{MAX_HP}")
        return False
    await trigger_death(user, session, bot)
    return True


async def trigger_death(user: User, session: AsyncSession, bot: Bot) -> None:
    """HP дошло до нуля — честный полный ресет: сердечки, лимит переносов,
    стрик задач, стрик рефлексии, и стрик КАЖДОЙ активной привычки (рекорды
    max_* при этом никогда не трогаем — это достижения навсегда)."""
    user.task_streak = 0
    user.reflection_streak = 0
    user.hp = BASE_HP
    user.daily_postpones_used = 0

    habits = (await session.execute(
        select(Habit).where(Habit.user_id == user.id, Habit.is_active.is_(True))
    )).scalars().all()
    for habit in habits:
        habit.current_streak = 0

    await _safe_send(
        bot,
        user.telegram_id,
        f"💔 <b>Твое здоровье упало до нуля.</b>\n\n"
        f"Все текущие стрики сброшены. Но это нормально: пропуски и усталость — часть пути.\n\n"
        f"Я восстановил тебе {BASE_HP} HP. Начнем новую серию, когда появятся силы! 🫂\n\n"
        f"<i>Рекорды никуда не делись — они остаются в профиле навсегда.</i>",
    )


async def increment_task_streak(user: User) -> None:
    if not user.is_recovery_mode:
        user.task_streak += 1
        user.task_max_streak = max(user.task_max_streak, user.task_streak)


async def reset_task_streak(user: User) -> None:
    if not user.is_recovery_mode:
        user.task_streak = 0


async def increment_reflection_streak(user: User) -> None:
    if not user.is_recovery_mode:
        user.reflection_streak += 1
        user.reflection_max_streak = max(user.reflection_max_streak, user.reflection_streak)


async def reset_reflection_streak(user: User) -> None:
    if not user.is_recovery_mode:
        user.reflection_streak = 0


async def increment_habit_streak(habit: Habit) -> None:
    habit.current_streak += 1
    habit.max_streak = max(habit.max_streak, habit.current_streak)


async def reset_habit_streak(habit: Habit) -> None:
    habit.current_streak = 0
