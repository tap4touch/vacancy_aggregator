from typing import List, Tuple, Optional

import os
import aiohttp
from aiogram import Router, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.state import get_active_slot
from db.users import ensure_user
from db.profiles import upsert_profile
from db.skills import fetch_all_skills
from utils.skills_matcher import suggest_skills
from utils.geoapify_quota import can_use, count

router = Router(name="profile")

class ProfileWizard(StatesGroup):
    region_choice = State()
    location_input = State()
    location_confirm = State()
    title_input = State()
    skill_intro = State()
    skill_suggest = State()
    remote_choice = State()
    salary_input = State()
    confirm = State()

async def _geo_forward(text: str) -> tuple[Optional[float], Optional[float], str]:
    text = (text or "").strip()
    key = os.environ.get("GEOAPIFY_KEY")
    if not key or not text:
        return None, None, text

    if not can_use("user", 1):
        return None, None, text

    url = "https://api.geoapify.com/v1/geocode/search"
    params = {"text": text, "apiKey": key, "limit": 1, "lang": "ru"}
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.get(url, params=params) as r:
                count("user", 1)
                if r.status != 200:
                    return None, None, text
                js = await r.json()
                feats = js.get("features") or []
                if not feats:
                    return None, None, text
                g = feats[0].get("geometry", {})
                coords = g.get("coordinates")
                if isinstance(coords, list) and len(coords) == 2:
                    lon, lat = coords
                    return float(lat), float(lon), text
    except Exception:
        return None, None, text
    return None, None, text



async def _geo_reverse(lat: float, lon: float) -> str:
    key = os.environ.get("GEOAPIFY_KEY")
    if not key:
        return f"{lat:.6f}, {lon:.6f}"

    if not can_use("user", 1):
        return f"{lat:.6f}, {lon:.6f}"

    url = "https://api.geoapify.com/v1/geocode/reverse"
    params = {"lat": lat, "lon": lon, "apiKey": key, "limit": 1, "lang": "ru"}
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.get(url, params=params) as r:
                count("user", 1)
                if r.status != 200:
                    return f"{lat:.6f}, {lon:.6f}"
                js = await r.json()
                feats = js.get("features") or []
                if not feats:
                    return f"{lat:.6f}, {lon:.6f}"
                props = feats[0].get("properties", {}) or {}
                return props.get("formatted") or f"{lat:.6f}, {lon:.6f}"
    except Exception:
        return f"{lat:.6f}, {lon:.6f}"

def kb_region():
    b = InlineKeyboardBuilder()
    b.button(text="Только рядом (50 км)", callback_data="wizard:region:near")
    b.button(text="Везде", callback_data="wizard:region:anywhere")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

def kb_location_confirm():
    b = InlineKeyboardBuilder()
    b.button(text="Да, верно", callback_data="wizard:loc:ok")
    b.button(text="Изменить", callback_data="wizard:loc:edit")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

def kb_skill_actions():
    b = InlineKeyboardBuilder()
    b.button(text="✅ Подтвердить", callback_data="wizard:skill:accept")
    b.button(text="➡️ Другое совпадение", callback_data="wizard:skill:next")
    b.button(text="➕ Следующий навык", callback_data="wizard:skill:new")
    b.button(text="🏁 Закончить", callback_data="wizard:skill:done")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1, 1, 1, 1)
    return b.as_markup()

def kb_skill_intro():
    b = InlineKeyboardBuilder()
    b.button(text="🏁 Закончить", callback_data="wizard:skill:done")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

def kb_remote():
    b = InlineKeyboardBuilder()
    b.button(text="Да, только удалёнку", callback_data="wizard:remote:yes")
    b.button(text="Нет, показывать не-удалёнку", callback_data="wizard:remote:no")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

def kb_salary_skip():
    b = InlineKeyboardBuilder()
    b.button(text="Пропустить", callback_data="wizard:salary:skip")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

def kb_confirm_save():
    b = InlineKeyboardBuilder()
    b.button(text="💾 Сохранить", callback_data="wizard:save")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

async def _replace_anchor(state: FSMContext, msg_or_cb, text: str, markup=None):
    data = await state.get_data()
    old = data.get("anchor")
    if isinstance(msg_or_cb, types.Message):
        chat_id = msg_or_cb.chat.id
        bot = msg_or_cb.bot
    else:
        chat_id = msg_or_cb.message.chat.id
        bot = msg_or_cb.message.bot
    if old:
        try:
            await bot.delete_message(chat_id, old)
        except TelegramBadRequest:
            pass
    if isinstance(msg_or_cb, types.Message):
        sent = await msg_or_cb.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        sent = await msg_or_cb.message.answer(text, reply_markup=markup, parse_mode="HTML")
        await msg_or_cb.answer()
    await state.update_data(anchor=sent.message_id)

async def _show_first_skill(state: FSMContext, msg_or_cb):
    d = await state.get_data()
    cands: List[Tuple[int, str, int]] = d.get("skill_candidates", [])
    idx: int = d.get("skill_idx", 0)
    if cands:
        sid, name, score = cands[min(idx, len(cands) - 1)]
        await _replace_anchor(state, msg_or_cb, f"Совпадение:\n{name}", markup=kb_skill_actions())
    else:
        await _replace_anchor(
            state,
            msg_or_cb,
            "Не найдено совпадений в базе навыков.\n"
            "Нажмите одну из кнопок ниже или отправьте новый текст навыка.",
            markup=kb_skill_actions(),
        )

@router.callback_query(F.data == "wizard:start")
async def wizard_start(cb: types.CallbackQuery, state: FSMContext):
    await state.clear()

    slot = get_active_slot(cb.message.chat.id)
    user_id = await ensure_user(cb.from_user.id)

    await state.update_data(
        user_id=user_id,
        slot=slot,
        consider_other_locations=False,
        profile_location=None,
        profile_latitude=None,
        profile_longitude=None,
        profile_title=None,
        confirmed_skill_ids=[],
        confirmed_skill_names=[],
        skill_candidates=[],
        skill_idx=0,
        wants_remote_only=False,
        min_salary=None,
    )

    try:
        await cb.message.delete()
    except TelegramBadRequest:
        pass

    await state.set_state(ProfileWizard.region_choice)
    await _replace_anchor(
        state,
        cb,
        f"📁 Профиль №{slot}\nГде искать вакансии?\n"
        "• «Только рядом» — в пределах 50 км от указанной точки.\n"
        "• «Везде» — по всему миру.",
        kb_region(),
    )

@router.callback_query(ProfileWizard.region_choice, F.data.startswith("wizard:region:"))
async def wizard_region(cb: types.CallbackQuery, state: FSMContext):
    anywhere = cb.data.endswith("anywhere")
    await state.update_data(consider_other_locations=anywhere)
    await state.set_state(ProfileWizard.location_input)
    await _replace_anchor(
        state,
        cb,
        "Отправьте локацию геопозицией (скрепка → Геопозиция) "
        "или введите город/адрес текстом.",
    )

@router.message(ProfileWizard.location_input, F.location)
async def wizard_location_geo(msg: types.Message, state: FSMContext):
    lat = msg.location.latitude
    lon = msg.location.longitude
    label = await _geo_reverse(lat, lon)
    await state.update_data(
        profile_latitude=lat,
        profile_longitude=lon,
        profile_location=label,
    )
    await state.set_state(ProfileWizard.title_input)
    await _replace_anchor(
        state,
        msg,
        f"Локация получена: {label}\nТеперь напишите желаемую должность (например, сварщик).",
    )


@router.message(ProfileWizard.location_input, F.text.len() > 1)
async def wizard_location_text(msg: types.Message, state: FSMContext):
    if not can_use("user", 1):
        await _replace_anchor(
            state, msg,
            "Лимиты на сегодня исчерпаны. Попробуйте завтра."
        )
        return

    lat, lon, label = await _geo_forward(msg.text)
    await state.update_data(
        profile_latitude=lat,
        profile_longitude=lon,
        profile_location=label or msg.text.strip(),
    )
    await state.set_state(ProfileWizard.location_confirm)
    await _replace_anchor(
        state,
        msg,
        f"Проверим адрес:\n{label or msg.text.strip()}\nВерно?",
        kb_location_confirm(),
    )

@router.callback_query(ProfileWizard.location_confirm, F.data == "wizard:loc:edit")
async def wizard_location_edit(cb: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileWizard.location_input)
    await _replace_anchor(state, cb, "Отправьте геопозицию или введи локацию текстом.")


@router.callback_query(ProfileWizard.location_confirm, F.data == "wizard:loc:ok")
async def wizard_location_ok(cb: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileWizard.title_input)
    await _replace_anchor(state, cb, "Напишите желаемую должность (например, сварщик).")

@router.message(ProfileWizard.title_input, F.text.len() > 1)
async def wizard_title(msg: types.Message, state: FSMContext):
    await state.update_data(profile_title=msg.text.strip())
    await state.set_state(ProfileWizard.skill_intro)
    await _replace_anchor(
        state,
        msg,
        "Вводите навыки по одному сообщению. Сначала предложу совпадения (по одному), "
        "потом нажимайте «🏁 Закончить».\nНапишите первый навык:",
        kb_skill_intro(),
    )

@router.message(ProfileWizard.skill_intro)
async def skill_query_start(msg: types.Message, state: FSMContext):
    q = (msg.text or "").strip()
    if not q:
        await _replace_anchor(state, msg, "Пусто. Введите навык текстом.", kb_skill_intro())
        return

    pairs = await fetch_all_skills()
    results = suggest_skills(q, pairs, top_k=20, min_score=50)
    cands: List[Tuple[int, str, int]] = [(r["skill_id"], r["skill_name"], r["score"]) for r in results]

    await state.update_data(skill_candidates=cands, skill_idx=0, last_query=q)
    await state.set_state(ProfileWizard.skill_suggest)
    await _show_first_skill(state, msg)

@router.message(ProfileWizard.skill_suggest)
async def skill_suggest_text_fallback(msg: types.Message, state: FSMContext):
    txt = (msg.text or "").strip()
    if not txt:
        await msg.answer("Жду нажатие одной из кнопок ниже. Или отправьте новый текст навыка.")
        return
    pairs = await fetch_all_skills()
    results = suggest_skills(txt, pairs, top_k=20, min_score=50)
    cands: List[Tuple[int, str, int]] = [(r["skill_id"], r["skill_name"], r["score"]) for r in results]
    await state.update_data(skill_candidates=cands, skill_idx=0, last_query=txt)
    await _show_first_skill(state, msg)


@router.callback_query(ProfileWizard.skill_suggest, F.data == "wizard:skill:next")
async def skill_next(cb: types.CallbackQuery, state: FSMContext):
    d = await state.get_data()
    cands: List[Tuple[int, str, int]] = d.get("skill_candidates", [])
    idx: int = d.get("skill_idx", 0)
    if idx + 1 < len(cands):
        await state.update_data(skill_idx=idx + 1)
    await _show_first_skill(state, cb)


@router.callback_query(ProfileWizard.skill_suggest, F.data == "wizard:skill:accept")
async def skill_accept(cb: types.CallbackQuery, state: FSMContext):
    d = await state.get_data()
    cands: List[Tuple[int, str, int]] = d.get("skill_candidates", [])
    idx: int = d.get("skill_idx", 0)
    if not cands:
        await cb.answer("Совпадений нет", show_alert=True)
        return
    sid, name, _ = cands[min(idx, len(cands) - 1)]

    ids: List[int] = d.get("confirmed_skill_ids", [])
    names: List[str] = d.get("confirmed_skill_names", [])
    if sid not in ids:
        ids.append(sid)
        names.append(name)
    await state.update_data(confirmed_skill_ids=ids, confirmed_skill_names=names)

    await state.set_state(ProfileWizard.skill_intro)
    await _replace_anchor(state, cb, "Навык добавлен. Введите следующий навык или нажмите «🏁 Закончить».", kb_skill_intro())


@router.callback_query(ProfileWizard.skill_suggest, F.data == "wizard:skill:new")
async def skill_new(cb: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileWizard.skill_intro)
    await _replace_anchor(state, cb, "Введите следующий навык.", kb_skill_intro())


@router.callback_query(F.data == "wizard:skill:done")
async def skill_done(cb: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileWizard.remote_choice)
    await _replace_anchor(state, cb, "Показывать только удалённые вакансии?", kb_remote())

@router.callback_query(ProfileWizard.remote_choice, F.data.startswith("wizard:remote:"))
async def wizard_remote(cb: types.CallbackQuery, state: FSMContext):
    wants = cb.data.endswith(":yes")
    await state.update_data(wants_remote_only=wants)
    await state.set_state(ProfileWizard.salary_input)
    await _replace_anchor(state, cb, "Введите минимальную зарплату в рублях (числом) или нажмите «Пропустить».",
                          kb_salary_skip())

@router.callback_query(ProfileWizard.salary_input, F.data == "wizard:salary:skip")
async def wizard_salary_skip(cb: types.CallbackQuery, state: FSMContext):
    await state.update_data(min_salary=None)
    await _ask_confirm(cb, state)

@router.message(ProfileWizard.salary_input, F.text.regexp(r"^\d{1,9}$"))
async def wizard_salary_ok(msg: types.Message, state: FSMContext):
    await state.update_data(min_salary=int(msg.text.strip()))
    await _ask_confirm(msg, state)

@router.message(ProfileWizard.salary_input)
async def wizard_salary_bad(msg: types.Message, state: FSMContext):
    await msg.answer("Введите только цифры или нажмите «Пропустить».")

async def _ask_confirm(msg_or_cb, state: FSMContext):
    d = await state.get_data()
    skills_txt = ", ".join(d.get("confirmed_skill_names", [])) or "—"
    coords = (
        f" ({d.get('profile_latitude'):.6f}, {d.get('profile_longitude'):.6f})"
        if d.get("profile_latitude") is not None and d.get("profile_longitude") is not None
        else ""
    )
    txt = (
        "🧾 <b>Итог профиля</b>\n"
        f"Слот: №{d.get('slot')}\n"
        f"Должность: {d.get('profile_title') or '—'}\n"
        f"Локация: {d.get('profile_location') or '—'}{coords}\n"
        f"Рассматривать другие регионы: {'да' if d.get('consider_other_locations') else 'нет'}\n"
        f"Только удаленные вакансии: {'да' if d.get('wants_remote_only') else 'нет'}\n"
        f"Мин. зарплата: {d.get('min_salary') if d.get('min_salary') is not None else '—'}\n"
        f"Навыки: {skills_txt}\n"
        "Сохранить профиль?"
    )
    await state.set_state(ProfileWizard.confirm)
    await _replace_anchor(state, msg_or_cb, txt, kb_confirm_save())


@router.callback_query(ProfileWizard.confirm, F.data == "wizard:save")
async def wizard_save(cb: types.CallbackQuery, state: FSMContext):
    d = await state.get_data()
    pid = await upsert_profile(
        telegram_id=cb.from_user.id,
        slot=int(d["slot"]),
        profile_title=d.get("profile_title") or "",
        consider_other_locations=bool(d.get("consider_other_locations")),
        profile_location=d.get("profile_location"),
        profile_latitude=d.get("profile_latitude"),
        profile_longitude=d.get("profile_longitude"),
        wants_remote_only=bool(d.get("wants_remote_only")),
        min_salary=d.get("min_salary"),
        skill_ids=list(d.get("confirmed_skill_ids") or []),
    )

    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ К профилю", callback_data="back_to_profile")
    kb.adjust(1)
    await cb.message.edit_text(f"✅ Профиль сохранён.", reply_markup=kb.as_markup())
    await cb.answer()
