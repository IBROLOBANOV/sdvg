from aiogram import Router, F
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.requests import get_or_create_user, get_timed_habits
from bot.utils.visuals import render_hp_bar
from bot.services.gamification_engine import FREE_DAILY_POSTPONES

router = Router()


@router.message(F.text == "📊 Мой Профиль/HP")
async def show_profile(message: Message, session: AsyncSession):
    user = await get_or_create_user(session, message.from_user.id)
    hp_bar = render_hp_bar(user.hp)

    if user.is_recovery_mode:
        postpone_text = "♾️ Переносы: безлимит (режим восстановления)"
    else:
        left = max(0, FREE_DAILY_POSTPONES - user.daily_postpones_used)
        postpone_text = f"📦 Переносов осталось: {left}/{FREE_DAILY_POSTPONES}"

    lines = [
        "👤 <b>Твой Профиль</b>",
        "",
        f"❤️ Здоровье: {hp_bar}",
        "",
        f"🔥 Стрик задач: <b>{user.task_streak} дней</b> (рекорд {user.task_max_streak})",
        f"📝 Стрик рефлексии: <b>{user.reflection_streak} дней</b> (рекорд {user.reflection_max_streak})",
    ]

    timed_habits = await get_timed_habits(session, user.id)
    if timed_habits:
        lines.append("")
        lines.append("🧘 <b>Стрик привычек:</b>")
        for h in timed_habits:
            if h.challenge_days:
                lines.append(f"{h.title} — {h.current_streak}/{h.challenge_days} дней (рекорд {h.max_streak})")
            else:
                lines.append(f"{h.title} — {h.current_streak} дней (рекорд {h.max_streak})")

    lines.append("")
    lines.append(f"<i>{postpone_text}</i>")

    await message.answer("\n".join(lines))


@router.message(F.text == "🌿Режим Восстановления")
async def toggle_recovery_mode(message: Message, session: AsyncSession):
    user = await get_or_create_user(session, message.from_user.id)
    user.is_recovery_mode = not user.is_recovery_mode
    await session.commit()
    if user.is_recovery_mode:
        text = "🛑 <b>Режим восстановления активирован.</b>\n\nПрогресс, HP и стрики в безопасности. Лимит задач снижен до 1, переносы безлимитны. Никаких штрафов за бездействие. 🫂"
    else:
        text = "✅ <b>Режим восстановления отключен!</b>\nВозвращаемся к обычным правилам."
    await message.answer(text)
