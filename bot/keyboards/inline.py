from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters.callback_data import CallbackData


class DeadlineCallback(CallbackData, prefix="deadline"):
    value: str


class TaskStatusCallback(CallbackData, prefix="task_status"):
    action: str
    task_id: int


class MicroRefCallback(CallbackData, prefix="micro_ref"):
    action: str
    task_id: int


class ManageCallback(CallbackData, prefix="manage"):
    horizon: str


class EditTaskCallback(CallbackData, prefix="edit_task"):
    action: str
    task_id: int


class BrainDumpCallback(CallbackData, prefix="brain_dump"):
    action: str
    dump_id: int


# ── Управление задачами (список -> действия -> срок -> дедлайн) ───────────

HORIZON_LABELS = {"daily": "Сегодня", "weekly": "Неделя", "monthly": "Месяц"}


class HorizonSwitchCallback(CallbackData, prefix="horizon_switch"):
    """Переключение отображаемого списка (Сегодня/Неделя/Месяц) — только фильтр, не мастер добавления."""
    horizon: str


class TaskMenuActionCallback(CallbackData, prefix="task_menu_action"):
    """➕ Добавить / ✏️ Изменить / 🗑 Удалить под списком задач текущего горизонта."""
    action: str  # add | edit | delete
    horizon: str


class TaskPickCallback(CallbackData, prefix="task_pick"):
    """Выбор конкретной задачи по номеру для редактирования или удаления."""
    mode: str  # edit | delete
    task_id: int


class TaskEditFieldCallback(CallbackData, prefix="task_edit_field"):
    """Что именно редактируем у выбранной задачи."""
    field: str  # title | deadline
    task_id: int


class TaskDeleteConfirmCallback(CallbackData, prefix="task_del_confirm"):
    task_id: int
    confirm: str  # yes | no


class NewTaskHorizonCallback(CallbackData, prefix="new_task_horizon"):
    """Выбор срока (День/Неделя/Месяц) на первом шаге добавления новой задачи."""
    horizon: str


def get_task_list_keyboard(tasks, horizon: str) -> InlineKeyboardMarkup:
    """Клавиатура под списком задач: переключатели горизонта + действия."""
    rows = [
        [
            InlineKeyboardButton(
                text=("• " if horizon == h else "") + label,
                callback_data=HorizonSwitchCallback(horizon=h).pack(),
            )
            for h, label in HORIZON_LABELS.items()
        ],
    ]
    action_row = [
        InlineKeyboardButton(text="➕ Добавить", callback_data=TaskMenuActionCallback(action="add", horizon=horizon).pack()),
    ]
    if tasks:
        action_row.append(InlineKeyboardButton(text="✏️ Изменить", callback_data=TaskMenuActionCallback(action="edit", horizon=horizon).pack()))
        action_row.append(InlineKeyboardButton(text="🗑 Удалить", callback_data=TaskMenuActionCallback(action="delete", horizon=horizon).pack()))
    rows.append(action_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_task_pick_keyboard(tasks, mode: str) -> InlineKeyboardMarkup:
    """Пронумерованные кнопки выбора задачи (для правки/удаления)."""
    buttons = [
        InlineKeyboardButton(text=str(i), callback_data=TaskPickCallback(mode=mode, task_id=t.id).pack())
        for i, t in enumerate(tasks, 1)
    ]
    rows = [buttons[i:i + 5] for i in range(0, len(buttons), 5)]
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_task_edit_field_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Текст", callback_data=TaskEditFieldCallback(field="title", task_id=task_id).pack()),
            InlineKeyboardButton(text="⏰ Дедлайн", callback_data=TaskEditFieldCallback(field="deadline", task_id=task_id).pack()),
        ],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")],
    ])


def get_task_delete_confirm_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, удалить", callback_data=TaskDeleteConfirmCallback(task_id=task_id, confirm="yes").pack()),
            InlineKeyboardButton(text="Отмена", callback_data=TaskDeleteConfirmCallback(task_id=task_id, confirm="no").pack()),
        ],
    ])


def get_new_task_horizon_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=NewTaskHorizonCallback(horizon=h).pack()) for h, label in HORIZON_LABELS.items()],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")],
    ])


# ── Управление привычками (список -> действия) ─────────────────────────────

class HabitMenuActionCallback(CallbackData, prefix="habit_menu_action"):
    action: str  # add | edit | delete


class HabitPickCallback(CallbackData, prefix="habit_pick"):
    mode: str  # edit | delete
    habit_id: int


class HabitDeleteConfirmCallback(CallbackData, prefix="habit_del_confirm"):
    habit_id: int
    confirm: str  # yes | no


def get_habit_action_row() -> list:
    """Строки кнопок действий, добавляются под списком привычек."""
    return [
        InlineKeyboardButton(text="➕ Добавить", callback_data=HabitMenuActionCallback(action="add").pack()),
        InlineKeyboardButton(text="✏️ Изменить", callback_data=HabitMenuActionCallback(action="edit").pack()),
    ]


def get_habit_action_row_2() -> list:
    return [
        InlineKeyboardButton(text="⏰ Время", callback_data=HabitMenuActionCallback(action="time").pack()),
        InlineKeyboardButton(text="🎯 Челлендж", callback_data=HabitMenuActionCallback(action="challenge").pack()),
    ]


def get_habit_action_row_3() -> list:
    return [
        InlineKeyboardButton(text="🗑 Удалить", callback_data=HabitMenuActionCallback(action="delete").pack()),
    ]


def get_habit_pick_keyboard(habits, mode: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=h.title, callback_data=HabitPickCallback(mode=mode, habit_id=h.id).pack())
        for h in habits
    ]
    rows = [[b] for b in buttons]
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_habit_delete_confirm_keyboard(habit_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, удалить", callback_data=HabitDeleteConfirmCallback(habit_id=habit_id, confirm="yes").pack()),
            InlineKeyboardButton(text="Отмена", callback_data=HabitDeleteConfirmCallback(habit_id=habit_id, confirm="no").pack()),
        ],
    ])


def get_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")]
    ])


# ── Визард "🎯 Запланировать" (3 задачи дня) ────────────────────────────────

class PlanSlotActionCallback(CallbackData, prefix="plan_slot_action"):
    action: str  # write | pick
    slot: int


class PlanPickExistingCallback(CallbackData, prefix="plan_pick_existing"):
    task_id: int
    slot: int


class PlanSlotEditorActionCallback(CallbackData, prefix="plan_slot_editor"):
    action: str  # text | deadline | delete | next
    slot: int


class PlanConfirmCallback(CallbackData, prefix="plan_confirm"):
    action: str  # yes | edit


class PlanEditPickSlotCallback(CallbackData, prefix="plan_edit_pick_slot"):
    slot: int


def get_plan_slot_action_kb(slot: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Написать/наговорить", callback_data=PlanSlotActionCallback(action="write", slot=slot).pack())],
        [InlineKeyboardButton(text="📋 Выбрать существующую", callback_data=PlanSlotActionCallback(action="pick", slot=slot).pack())],
        [InlineKeyboardButton(text="❌ Отменить планирование", callback_data="fsm_cancel")],
    ])


def get_plan_pick_existing_kb(tasks, slot: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{t.title[:40]} ({t.horizon})",
            callback_data=PlanPickExistingCallback(task_id=t.id, slot=slot).pack(),
        )]
        for t in tasks
    ]
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data=PlanSlotActionCallback(action="back_to_menu", slot=slot).pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_plan_slot_editor_kb(slot: int, is_last: bool) -> InlineKeyboardMarkup:
    next_text = "✅ Готово, дальше" if not is_last else "✅ Готово, к подтверждению"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Текст", callback_data=PlanSlotEditorActionCallback(action="text", slot=slot).pack()),
            InlineKeyboardButton(text="⏰ Дедлайн", callback_data=PlanSlotEditorActionCallback(action="deadline", slot=slot).pack()),
        ],
        [InlineKeyboardButton(text="🗑 Удалить, выбрать другую", callback_data=PlanSlotEditorActionCallback(action="delete", slot=slot).pack())],
        [InlineKeyboardButton(text=next_text, callback_data=PlanSlotEditorActionCallback(action="next", slot=slot).pack())],
    ])


def get_plan_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, закончить", callback_data=PlanConfirmCallback(action="yes").pack()),
        InlineKeyboardButton(text="✏️ Редактировать", callback_data=PlanConfirmCallback(action="edit").pack()),
    ]])


def get_plan_edit_pick_kb(plan_tasks) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"{t.plan_slot}. {t.title[:40]}", callback_data=PlanEditPickSlotCallback(slot=t.plan_slot).pack())]
        for t in plan_tasks
    ]
    rows.append([InlineKeyboardButton(text="◀️ Назад к подтверждению", callback_data=PlanConfirmCallback(action="back").pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_brain_dump_decision_kb(dump_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📌 Превратить в задачу", callback_data=BrainDumpCallback(action="convert", dump_id=dump_id).pack())],
        [InlineKeyboardButton(text="📥 Оставить во входящих", callback_data=BrainDumpCallback(action="keep", dump_id=dump_id).pack())],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")],
    ])


# ── Банк идей (мысли: сброс / банка / золотые) ──────────────────────────────

class IdeaBankMenuCallback(CallbackData, prefix="idea_menu"):
    action: str  # quick | inbox | golden


class IdeaPickCallback(CallbackData, prefix="idea_pick"):
    source: str  # inbox | golden
    dump_id: int


class IdeaEditorActionCallback(CallbackData, prefix="idea_action"):
    action: str  # to_task | edit | save_golden | delete | back
    source: str
    dump_id: int


def get_idea_bank_menu_kb(inbox_count: int, golden_count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📌 Сбросить мысль", callback_data=IdeaBankMenuCallback(action="quick").pack())],
        [InlineKeyboardButton(text=f"🫙 Банка идей ({inbox_count})", callback_data=IdeaBankMenuCallback(action="inbox").pack())],
        [InlineKeyboardButton(text=f"✨ Золотые идеи ({golden_count})", callback_data=IdeaBankMenuCallback(action="golden").pack())],
    ])


def get_idea_pick_kb(thoughts, source: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=str(i), callback_data=IdeaPickCallback(source=source, dump_id=t.id).pack())
        for i, t in enumerate(thoughts, 1)
    ]
    rows = [buttons[i:i + 5] for i in range(0, len(buttons), 5)]
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="idea_menu_back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_idea_editor_kb(dump_id: int, source: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➡️ Перевести в задачу", callback_data=IdeaEditorActionCallback(action="to_task", source=source, dump_id=dump_id).pack())],
        [InlineKeyboardButton(text="✏️ Редактировать", callback_data=IdeaEditorActionCallback(action="edit", source=source, dump_id=dump_id).pack())],
        [InlineKeyboardButton(text="⭐ Сохранить в золотые", callback_data=IdeaEditorActionCallback(action="save_golden", source=source, dump_id=dump_id).pack())],
        [InlineKeyboardButton(text="🗑 Удалить", callback_data=IdeaEditorActionCallback(action="delete", source=source, dump_id=dump_id).pack())],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=IdeaEditorActionCallback(action="back", source=source, dump_id=dump_id).pack())],
    ])


def get_deadline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Без дедлайна", callback_data=DeadlineCallback(value="none").pack())],
        [InlineKeyboardButton(text="+1 час", callback_data=DeadlineCallback(value="1h").pack()),
         InlineKeyboardButton(text="+3 часа", callback_data=DeadlineCallback(value="3h").pack())],
        [InlineKeyboardButton(text="До конца дня (23:59)", callback_data=DeadlineCallback(value="eod").pack())],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")],
    ])


def get_add_more_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Добавить еще", callback_data="plan_add_more"),
         InlineKeyboardButton(text="Готово", callback_data="plan_done")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")],
    ])
