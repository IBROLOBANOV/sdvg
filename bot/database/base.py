"""
⚠️ ВАЖНО ПРО МИГРАЦИИ: это не Alembic, а простой авто-патчер для SQLite —
он умеет только ДОБАВЛЯТЬ отсутствующие колонки в уже существующие
таблицы. Он НЕ умеет менять типы колонок, первичные ключи или
переименовывать таблицы.

Если в БД когда-либо понадобится изменить PRIMARY KEY существующей
таблицы (как это один раз уже случилось с users.telegram_id -> users.id
в этом проекте) — эта функция не справится молча-корректно: SQLite физически
не поддерживает ALTER TABLE ... для смены PK. В таком случае ниже стоит
явная проверка (_check_incompatible_schema), которая ОСТАНОВИТ запуск
бота с понятной ошибкой вместо того, чтобы дать ему упасть в случайном
месте на "no such column: users.id" при первом реальном запросе.

Если ты видишь эту ошибку при апгрейде с более старой версии бота —
самый безопасный вариант для проекта без важных прод-данных: сохранить
data/bot.db как бэкап и удалить оригинал, чтобы бот создал файл заново.
Если данные важны — нужен отдельный ручной скрипт миграции (перенести
данные в новую схему), это НЕ делается автоматически.
"""
from sqlalchemy import text, event
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase
from bot.config import config

DATABASE_URL = config.DATABASE_URL

# connect_args={"timeout": 30} страхует sqlite3-уровень, но при пуле с
# несколькими открываемыми соединениями надежнее явно проставлять PRAGMA
# на КАЖДОЕ новое соединение через событие "connect" — иначе WAL/busy_timeout
# могли применяться только к самому первому соединению (то, что использовал
# create_tables() при старте), а не ко всем остальным из пула, из-за чего
# конкурентная запись планировщика и живого пользователя могла словить
# "database is locked" почти сразу, а не терпеливо ждать освобождения.
engine = create_async_engine(DATABASE_URL, echo=False, connect_args={"timeout": 30})
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


class Base(DeclarativeBase):
    pass


class IncompatibleSchemaError(RuntimeError):
    pass


async def create_tables() -> None:
    """Создает отсутствующие таблицы и докатывает отсутствующие колонки в уже существующие (SQLite)."""
    async with engine.begin() as conn:
        if DATABASE_URL.startswith("sqlite"):
            await _check_incompatible_schema(conn)

        await conn.run_sync(Base.metadata.create_all)

        if DATABASE_URL.startswith("sqlite"):
            await _ensure_sqlite_columns(conn)


async def _check_incompatible_schema(conn) -> None:
    """
    users.id — первичный ключ с версии, где ввели внутренний PK отдельно
    от telegram_id. Если таблица users уже существует, но колонки id в
    ней нет — это база от ДО этого изменения, автопатчер колонок ее не
    спасет (нельзя ALTER TABLE поменять PRIMARY KEY в SQLite).
    """
    result = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name='users'"))
    if result.fetchone() is None:
        return  # таблицы еще нет вообще — create_all создаст ее сразу в правильной схеме

    result = await conn.execute(text("PRAGMA table_info(users)"))
    existing_columns = {row[1] for row in result.fetchall()}
    if "id" not in existing_columns:
        raise IncompatibleSchemaError(
            "БД похожа на версию бота ДО перехода на внутренний users.id "
            "(сейчас первичным ключом у users все еще выглядит telegram_id). "
            "Автоматический патчер колонок не может поменять PRIMARY KEY в SQLite. "
            "Сохрани текущий файл БД как бэкап и удали оригинал, чтобы бот создал "
            "свежую схему, либо напиши отдельный скрипт миграции данных."
        )


async def _ensure_sqlite_columns(conn) -> None:
    """
    Обобщенный автопатчер: сравнивает реальные колонки каждой таблицы в
    SQLite с тем, что описано в текущих моделях (Base.metadata), и
    доливает недостающие через ALTER TABLE ... ADD COLUMN. Работает для
    ЛЮБых новых колонок, добавленных в models.py в будущем — не требует
    ручного перечисления, как раньше.

    Ограничение: ALTER TABLE ADD COLUMN в SQLite не поддерживает
    произвольные DEFAULT-выражения и NOT NULL без DEFAULT для непустых
    таблиц — поэтому все новые колонки должны быть nullable или иметь
    простой константный default (см. models.py).
    """
    for table in Base.metadata.sorted_tables:
        result = await conn.execute(text(f"PRAGMA table_info({table.name})"))
        existing_columns = {row[1] for row in result.fetchall()}

        for column in table.columns:
            if column.name in existing_columns:
                continue
            col_type = column.type.compile(dialect=conn.dialect)
            ddl = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}"
            if column.default is not None and column.default.is_scalar:
                default_value = column.default.arg
                if isinstance(default_value, bool):
                    ddl += f" DEFAULT {int(default_value)}"
                elif isinstance(default_value, (int, float)):
                    ddl += f" DEFAULT {default_value}"
            await conn.execute(text(ddl))
