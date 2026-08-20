from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

MENU_BUTTONS = {
    "🎲 Что делать?",
    "📂 Управление задачами",
    "⚜️Банк идей",
    "📝 Вечерняя рефлексия",
    "📊 Мой Профиль/HP",
    "🧘 Трекер привычек",
    "🌿Режим Восстановления",
    "🍅 Спринт",
}


def get_main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📂 Управление задачами"), KeyboardButton(text="🎲 Что делать?")],
            [KeyboardButton(text="⚜️Банк идей"), KeyboardButton(text="📝 Вечерняя рефлексия")],
            [KeyboardButton(text="📊 Мой Профиль/HP"), KeyboardButton(text="🧘 Трекер привычек")],
            [KeyboardButton(text="🌿Режим Восстановления"), KeyboardButton(text="🍅 Спринт")],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )
