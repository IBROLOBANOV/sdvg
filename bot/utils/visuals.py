def render_hp_bar(current_hp: int) -> str:
    current_hp = max(0, min(current_hp, 6))
    return "❤️" * current_hp + "🤍" * (6 - current_hp)
