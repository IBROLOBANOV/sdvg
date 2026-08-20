from aiogram.fsm.state import State, StatesGroup


class EveningReflection(StatesGroup):
    task_review = State()
    micro_reflection = State()
    general_reflection = State()


class EditTask(StatesGroup):
    waiting_new_title = State()
    waiting_new_deadline = State()


class CreateTask(StatesGroup):
    """➕ Добавить в 📂 Управлении задачами (и «➡️ Перевести в задачу» из Банка идей) —
    текст -> срок -> дедлайн."""
    waiting_title = State()
    waiting_horizon = State()
    waiting_deadline = State()


class EditHabit(StatesGroup):
    waiting_new_title = State()


class SetHabitTime(StatesGroup):
    waiting_time = State()


class SetHabitChallenge(StatesGroup):
    waiting_days = State()


class TaskSprint(StatesGroup):
    """🍅 Спринт по задаче: таймер (авто-финиш фоновой задачей или ручной Стоп) -> результат -> при "нет" новый срок."""
    running = State()
    waiting_reschedule = State()


class DailyPlanning(StatesGroup):
    """
    🎯 Полноценный визард утреннего планирования: 3 слота задач, у каждого
    свой мини-редактор, в конце обязательное подтверждение "Да/Редактировать".
    last_planned_date проставляется ТОЛЬКО на финальное "Да".
    """
    slot_action = State()        # "Задача N: написать/наговорить или выбрать существующую?"
    waiting_title = State()      # ввод новой задачи текстом/голосом
    picking_existing = State()   # выбор из недельных/месячных/вчерашних перенесенных
    slot_editor = State()        # задача в слоте заполнена: текст/дедлайн/удалить/дальше
    editing_slot_title = State()
    editing_slot_deadline = State()
    confirm = State()            # "Закончить планирование? Да / Редактировать"
    review_pick_slot = State()   # при "Редактировать" — какой слот трогаем


class CreateHabit(StatesGroup):
    waiting_title = State()


class QuickDump(StatesGroup):
    """📌 Сбросить мысль — быстрый ввод новой мысли в Банк идей."""
    waiting_text = State()


class EditIdea(StatesGroup):
    """✏️ Редактировать — правка текста уже сохраненной мысли."""
    waiting_new_text = State()
