import asyncio
import logging
import os
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from bot.config import config
from bot.database.base import create_tables, async_session
from bot.middlewares.db import DbSessionMiddleware
from bot.middlewares.auth import AuthMiddleware
from bot.middlewares.menu_guard import MenuGuardMiddleware
from bot.services.scheduler import setup_scheduler
from bot.handlers.cancel import router as cancel_router
from bot.handlers.start import router as start_router
from bot.handlers.gamification import router as gamification_router
from bot.handlers.planning import router as planning_router
from bot.handlers.reflection import router as reflection_router
from bot.handlers.tasks import router as tasks_router
from bot.handlers.habits import router as habits_router
from bot.handlers.sprint import router as sprint_router
from bot.handlers.brain_dump import router as brain_dump_router


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    os.makedirs("data", exist_ok=True)
    os.makedirs("temp", exist_ok=True)
    await create_tables()

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.update.middleware(DbSessionMiddleware(session_pool=async_session))
    dp.update.middleware(AuthMiddleware())
    dp.message.middleware(MenuGuardMiddleware())

    # cancel первым, brain_dump последним
    dp.include_routers(
        cancel_router,
        start_router,
        gamification_router,
        planning_router,
        reflection_router,
        tasks_router,
        habits_router,
        sprint_router,
        brain_dump_router,
    )

    scheduler = AsyncIOScheduler(timezone=config.TIMEZONE)
    await setup_scheduler(scheduler, bot, async_session)
    scheduler.start()
    logging.info("ADHD Focus Bot (hybrid) запущен!")
    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Бот остановлен.")
