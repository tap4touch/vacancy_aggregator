from aiogram import Router, F, types
from aiogram.types import Message, CallbackQuery
from aiogram.filters import CommandStart
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from bot.feed import start_favorites, start_feed
from bot.keyboards import main_menu_kb, profiles_kb, profile_menu_kb, about_kb, back_to_main_kb
from bot.state import LAST_MAIN_MSG_ID, get_active_slot, set_active_slot

from db.users import ensure_user, is_vip_by_telegram
from db.profiles import get_profile_summary, get_profile_full

router = Router(name="menu")

async def delete_last_main_if_any(msg_or_cb):
    chat_id = msg_or_cb.chat.id if isinstance(msg_or_cb, Message) else msg_or_cb.message.chat.id
    bot = msg_or_cb.bot if isinstance(msg_or_cb, Message) else msg_or_cb.message.bot
    msg_id = LAST_MAIN_MSG_ID.get(chat_id)
    if not msg_id:
        return
    try:
        await bot.delete_message(chat_id, msg_id)
    except TelegramBadRequest:
        pass
    finally:
        LAST_MAIN_MSG_ID.pop(chat_id, None)

async def send_main_menu(msg_or_cb):
    chat_id = msg_or_cb.chat.id if isinstance(msg_or_cb, Message) else msg_or_cb.message.chat.id
    await delete_last_main_if_any(msg_or_cb)
    text = (
        "Привет! Это агрегатор вакансий.\n"
        "Выберите действие:"
    )
    if isinstance(msg_or_cb, Message):
        sent = await msg_or_cb.answer(text, reply_markup=main_menu_kb())
    else:
        sent = await msg_or_cb.message.answer(text, reply_markup=main_menu_kb())
        await msg_or_cb.answer()
    LAST_MAIN_MSG_ID[chat_id] = sent.message_id

def _format_profile_summary(slot: int, s: dict | None) -> str:
    """Собираем текст для меню профиля (без навыков)."""
    if not s:
        return (
            f"📁 Профиль №{slot}\n"
            f"— пока не заполнен. Нажмите «✏️ Заполнить/изменить профиль»."
        )
    title = s.get("profile_title") or "—"
    loc = s.get("profile_location") or "—"
    remote = "да" if s.get("wants_remote_only") else "нет"
    anywhere = "да" if s.get("consider_other_locations") else "нет"
    salary = s.get("min_salary")
    salary_txt = str(salary) if salary is not None else "—"
    return (
        f"📁 Профиль №{slot}\n"
        f"Должность: {title}\n"
        f"Локация: {loc}\n"
        f"Удаленные вакансии: {remote}\n"
        f"Рассматривать другие регионы: {anywhere}\n"
        f"Мин. зарплата (RUB): {salary_txt}\n\n"
        "Действия:\n"
        "— 🔎 Начать поиск\n— ⭐ Избранные\n— ✏️ Заполнить/изменить профиль\n— ↩️ К выбору профиля"
    )

async def _render_profile_menu(cb_or_msg: types.Message | CallbackQuery, slot: int):
    if isinstance(cb_or_msg, CallbackQuery):
        user_tg_id = cb_or_msg.from_user.id
        message = cb_or_msg.message
    else:
        user_tg_id = cb_or_msg.from_user.id
        message = cb_or_msg

    user_id = await ensure_user(user_tg_id)
    summary = await get_profile_summary(user_id, slot)
    text = _format_profile_summary(slot, summary)

    await message.edit_text(text, reply_markup=profile_menu_kb())
    if isinstance(cb_or_msg, CallbackQuery):
        await cb_or_msg.answer()

@router.message(CommandStart())
async def on_start(msg: Message):
    await send_main_menu(msg)

@router.callback_query(F.data == "back_to_main")
async def on_back_to_main(cb: CallbackQuery):
    await cb.message.edit_text("Главное меню.", reply_markup=main_menu_kb())
    LAST_MAIN_MSG_ID[cb.message.chat.id] = cb.message.message_id
    await cb.answer()

@router.callback_query(F.data == "menu_profiles")
async def on_menu_profiles(cb: CallbackQuery):
    vip = await is_vip_by_telegram(cb.from_user.id)
    text = (
        "🧩 Меню профилей\n"
        "У тебя VIP: доступны слоты 1–3.\n" if vip else "У тебя FREE: доступен только один слот.\n"
        "Выбери профиль:"
    )
    await cb.message.edit_text(text, reply_markup=profiles_kb(vip))
    await cb.answer()

@router.callback_query(F.data.startswith("profile_slot:"))
async def on_profile_slot(cb: CallbackQuery):
    slot = int(cb.data.split(":")[1])
    vip = await is_vip_by_telegram(cb.from_user.id)
    if not vip and slot > 1:
        await cb.answer("Слот недоступен без VIP.", show_alert=True)
        return

    set_active_slot(cb.message.chat.id, slot)

    await _render_profile_menu(cb, slot)

@router.callback_query(F.data == "menu_about")
async def on_menu_about(cb: CallbackQuery):
    text = (
        "ℹ️ О боте / тарифы\n"
        "FREE: 1 профиль, 15 сохранённых.\n"
        "VIP: до 3 профилей, 30 сохранённых на профиль."
    )
    await cb.message.edit_text(text, reply_markup=about_kb())
    await cb.answer()

@router.callback_query(F.data == "buy_vip")
async def on_buy_vip(cb: CallbackQuery):
    text = "💳 Оформление VIP"
    await cb.message.edit_text(text, reply_markup=back_to_main_kb())
    await cb.answer()

@router.callback_query(F.data == "save_profile_stub")
async def on_save_profile_stub(cb: CallbackQuery):
    slot = get_active_slot(cb.message.chat.id)
    await _render_profile_menu(cb, slot)

@router.callback_query(F.data == "back_to_profile")
async def on_back_to_profile(cb: CallbackQuery):
    slot = get_active_slot(cb.message.chat.id)
    await _render_profile_menu(cb, slot)

@router.callback_query(F.data == "stub_saved")
async def on_stub_saved(cb: CallbackQuery, state: FSMContext):
    await start_favorites(cb, state)

@router.callback_query(F.data == "start_search")
async def on_start_search(cb: CallbackQuery, state: FSMContext):
    slot = get_active_slot(cb.message.chat.id)
    user_id = await ensure_user(cb.from_user.id)
    profile = await get_profile_full(user_id, slot)
    if not profile or profile.get("profile_latitude") is None or profile.get("profile_longitude") is None:
        try:
            await cb.message.edit_text(
                f"⚠️ Профиль №{slot} не заполнен.\n"
                "Заполните профиль и попробуй снова.",
                reply_markup=profile_menu_kb()
            )
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e):
                raise
        await cb.answer()
        return

    await start_feed(cb, state)

