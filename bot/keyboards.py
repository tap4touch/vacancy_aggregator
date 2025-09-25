from aiogram.utils.keyboard import InlineKeyboardBuilder

def main_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Выбрать профиль", callback_data="menu_profiles")
    kb.button(text="О боте / тарифы", callback_data="menu_about")
    kb.adjust(1)
    return kb.as_markup()

def profiles_kb(is_vip: bool):
    kb = InlineKeyboardBuilder()
    kb.button(text="Профиль 1", callback_data="profile_slot:1")
    if is_vip:
        kb.button(text="Профиль 2", callback_data="profile_slot:2")
        kb.button(text="Профиль 3", callback_data="profile_slot:3")
    kb.button(text="↩️ В главное меню", callback_data="back_to_main")
    kb.adjust(1)
    return kb.as_markup()

def profile_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="🔎 Начать поиск", callback_data="start_search")
    kb.button(text="⭐ Избранные", callback_data="stub_saved")
    kb.button(text="✏️ Заполнить/изменить профиль", callback_data="wizard:start")
    kb.button(text="↩️ К выбору профиля", callback_data="menu_profiles")
    kb.adjust(1)
    return kb.as_markup()

def about_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="💳 Приобрести подписку", callback_data="buy_vip")
    kb.button(text="↩️ В главное меню", callback_data="back_to_main")
    kb.adjust(1)
    return kb.as_markup()

def back_to_main_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ В главное меню", callback_data="back_to_main")
    kb.adjust(1)
    return kb.as_markup()
