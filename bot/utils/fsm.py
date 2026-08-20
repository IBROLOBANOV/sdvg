from datetime import datetime, timezone
from aiogram.fsm.context import FSMContext

FSM_TIMEOUT_SECONDS = 30 * 60


def _now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


async def start_fsm_session(state: FSMContext) -> None:
    now = _now_ts()
    await state.update_data(fsm_started_at=now, fsm_last_activity=now)


async def is_fsm_session_expired(state: FSMContext) -> bool:
    data = await state.get_data()
    last_activity = data.get("fsm_last_activity", data.get("fsm_started_at"))
    if not last_activity:
        return False
    return _now_ts() - float(last_activity) > FSM_TIMEOUT_SECONDS


async def expire_if_needed(state: FSMContext) -> bool:
    if await is_fsm_session_expired(state):
        await state.clear()
        return True
    await state.update_data(fsm_last_activity=_now_ts())
    return False
