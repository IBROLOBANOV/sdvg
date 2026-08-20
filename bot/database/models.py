from datetime import datetime, timezone, date
from typing import Optional
from sqlalchemy import BigInteger, String, Integer, Boolean, Text, DateTime, Date, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from bot.database.base import Base


def utc_now():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    # Внутренний PK, не зависит от Telegram. telegram_id — уникальный, но
    # НЕ первичный ключ, чтобы задачи/привычки/рефлексии/мысли ссылались
    # на стабильный внутренний id, а не на внешний идентификатор Telegram.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    timezone: Mapped[str] = mapped_column(String, default="Europe/Moscow")
    hp: Mapped[int] = mapped_column(Integer, default=3)
    task_streak: Mapped[int] = mapped_column(Integer, default=0)
    task_max_streak: Mapped[int] = mapped_column(Integer, default=0)
    reflection_streak: Mapped[int] = mapped_column(Integer, default=0)
    reflection_max_streak: Mapped[int] = mapped_column(Integer, default=0)
    is_recovery_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    daily_postpones_used: Mapped[int] = mapped_column(Integer, default=0)
    last_planned_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    last_reflected_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Трекинг "уже отправили сегодня" для персональных per-timezone пушей (см. scheduler.py)
    last_morning_push_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    last_evening_push_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    last_midnight_reset_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    last_weekly_recap_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    last_monthly_recap_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(Text)
    horizon: Mapped[str] = mapped_column(String, default="daily")
    deadline: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    postpone_count: Mapped[int] = mapped_column(Integer, default=0)
    reminded_24h: Mapped[bool] = mapped_column(Boolean, default=False)
    reminded_2h: Mapped[bool] = mapped_column(Boolean, default=False)
    overdue_notified: Mapped[bool] = mapped_column(Boolean, default=False)
    # Задача входит в дневной план (см. полноценный визард "🎯 Запланировать")
    plan_slot: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 1/2/3 — позиция в плане дня, или None
    plan_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)  # на какой день распланирована
    # True — создана прямо в визарде планирования ("написать/наговорить" в слот),
    # это не самостоятельная задача, а черновик слота. Если слот освобождают
    # (повторный /plan, удаление слота, редактирование) — такую задачу удаляем
    # целиком, а не просто снимаем с плана, иначе она молча попадет в ночной
    # штраф как "невыполненная", хотя пользователь фактически её отменил.
    # False — задача существовала ДО визарда (выбрана через "выбрать существующую"),
    # такую при снятии со слота просто отвязываем, не удаляя.
    created_for_plan: Mapped[bool] = mapped_column(Boolean, default=False)
    # Исходный horizon задачи ДО того, как её выбрали в дневной план (assign_task_to_plan
    # перезаписывает horizon на "daily" на время, пока задача в плане). Нужен, чтобы при
    # отвязывании от плана вернуть недельную/месячную задачу обратно в её горизонт,
    # а не оставлять её "daily" навсегда.
    original_horizon: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Reflection(Base):
    __tablename__ = "reflections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    raw_text: Mapped[str] = mapped_column(Text)
    task_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("tasks.id"), nullable=True)
    tags: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class BrainDump(Base):
    __tablename__ = "brain_dump"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    content: Mapped[str] = mapped_column(Text)
    is_processed: Mapped[bool] = mapped_column(Boolean, default=False)
    is_golden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Habit(Base):
    __tablename__ = "habits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    reminder_time: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # "HH:MM", локальное время пользователя
    last_reminded_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    current_streak: Mapped[int] = mapped_column(Integer, default=0)
    max_streak: Mapped[int] = mapped_column(Integer, default=0)
    challenge_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # личный челлендж, напр. 100


class HabitLog(Base):
    __tablename__ = "habit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    habit_id: Mapped[int] = mapped_column(Integer, ForeignKey("habits.id"), index=True)
    date: Mapped[date] = mapped_column(Date)
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False)
