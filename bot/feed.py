from typing import Any, Dict, List, Optional, Sequence

from aiogram import Router, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from rapidfuzz import fuzz

from bot.state import get_active_slot
from db.users import ensure_user
from db.profiles import get_profile_full, bump_radius_step
from db.vacancies import fetch_candidates_in_bbox
from db.viewed import upsert_view, get_favorites, remove_from_favorites
from utils.geo import bbox_deltas, haversine_km
from db.pool import pool as dbpool
from db.currencies import get_rates_map

WRATIO = 70
RING_KM = 25

router = Router(name="feed")

def _normalize(s: str) -> str:
    return (s or "").strip().lower().replace("ё", "е")

def _skill_overlap_ratio(user_skills: Sequence[int], vac_skills: Sequence[int]) -> float:
    if not user_skills:
        return 0.0
    us = set(int(x) for x in user_skills)
    vs = set(int(x) for x in (vac_skills or []))
    return len(us & vs) / float(len(us))

def _format_salary(smin: Optional[int], smax: Optional[int], currency: Optional[str]) -> str:
    if smin is None and smax is None:
        return "—"
    cur = (currency or "").upper()
    if smin is not None and smax is not None:
        return f"{smin:,}–{smax:,} {cur}".replace(",", " ")
    if smin is not None:
        return f"от {smin:,} {cur}".replace(",", " ")
    return f"до {smax:,} {cur}".replace(",", " ")

def _format_card(v: Dict[str, Any]) -> str:
    title = v["title"]
    employer = v.get("employer_name") or "—"
    loc = v.get("vacancy_location") or "—"
    salary = _format_salary(v.get("salary_min"), v.get("salary_max"), v.get("currency"))
    work_format = v.get("work_format") or "—"
    remote = " • Удалёнка" if v.get("is_remote") else ""
    dist = v.get("distance_km")
    dist_line = f"\nРасстояние: {dist:.1f} км" if dist is not None else ""
    descr = v.get("description") or "—"

    return (
        f"<b>{title}</b>{remote}\n"
        f"{employer} • {loc}\n"
        f"Формат: {work_format}\n"
        f"Зарплата: {salary}{dist_line}\n\n"
        f"{descr}"
    )

async def safe_edit_text(message: types.Message, text: str, reply_markup: types.InlineKeyboardMarkup | None = None):
    if (message.text or "") == text and (message.reply_markup == reply_markup):
        return
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            return
        raise

def _to_rub(value: Optional[float], currency: Optional[str], rates: dict[str, float]) -> Optional[float]:
    if value is None or not currency:
        return None
    rate = rates.get(currency.upper())
    if rate is None:
        return None
    return float(value) * float(rate)

def _passes_salary_filter(desired_rub: Optional[float], smin: Optional[int], smax: Optional[int],
                          currency: Optional[str], rates: dict[str, float]) -> bool:
    if desired_rub is None:
        return True

    smin_rub = _to_rub(smin, currency, rates)
    smax_rub = _to_rub(smax, currency, rates)

    if smin_rub is not None and smax_rub is not None:
        return (smin_rub >= desired_rub) or (smin_rub <= desired_rub <= smax_rub)
    if smin_rub is not None:
        return smin_rub >= desired_rub
    if smax_rub is not None:
        return desired_rub <= smax_rub
    return False

def _no_results_kb() -> types.InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔁 Попробовать ещё раз", callback_data="feed:retry")
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

def _no_results_text(near_only: bool) -> str:
    if near_only:
        return (
            "Подходящих вакансий рядом не нашли.\n"
            "Попробуйте изменить профиль: укажите другую должность, снизьте зарплатные требования "
            "или разрешите поиск в других локациях."
        )
    return (
        "Подходящих вакансий не нашли.\n"
        "Попробуйте изменить профиль: должность, навыки или минимальную зарплату. "
    )

def _feed_kb(vacancy_url: str, fav: bool) -> types.InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="👎", callback_data="feed:skip")
    b.button(text="👍", callback_data="feed:like")
    b.button(text="🔗 Открыть", url=vacancy_url)
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(2, 2)
    return b.as_markup()

def _favorites_kb(vacancy_url: str, has_prev: bool, has_next: bool) -> types.InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="⏮", callback_data="fav:prev" if has_prev else "fav:none")
    b.button(text="⏭", callback_data="fav:next" if has_next else "fav:none")
    b.button(text="🗑 Удалить из избранного", callback_data="fav:remove")
    b.button(text="🔗 Открыть", url=vacancy_url)
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(2, 1, 2)
    return b.as_markup()

async def _build_ring_candidates(*, profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    prof_title = _normalize(profile["profile_title"] or "")
    prof_skills: List[int] = profile.get("skill_ids") or []
    lat0 = float(profile["profile_latitude"])
    lon0 = float(profile["profile_longitude"])
    radius_step = max(0, int(profile["radius_step"]))
    R = RING_KM * (2 ** radius_step)

    dlat, dlon = bbox_deltas(lat0, R)
    rates = await get_rates_map()

    rows = await fetch_candidates_in_bbox(
        profile_id=profile["profile_id"],
        wants_remote_only=profile["wants_remote_only"],
        lat0=lat0,
        lon0=lon0,
        dlat=dlat,
        dlon=dlon,
    )

    out: List[Dict[str, Any]] = []
    for (vacancy_id, title, vac_skill_ids, vlat, vlon, url, smin, smax, cur, employer, vloc, is_remote, descr, work_fmt) in rows:
        dist_km = haversine_km(lat0, lon0, float(vlat), float(vlon))
        if dist_km > R:
            continue

        wr = int(round(fuzz.WRatio(prof_title, _normalize(title))))
        overlap = _skill_overlap_ratio(prof_skills, vac_skill_ids or [])

        pass_wratio = wr >= WRATIO
        pass_skills = bool(prof_skills) and (overlap >= 0.5)
        if not (pass_wratio or pass_skills):
            continue

        desired = profile.get("min_salary")
        if not _passes_salary_filter(desired_rub=float(desired) if desired is not None else None,
                                     smin=smin, smax=smax, currency=cur, rates=rates):
            continue

        out.append({
            "vacancy_id": int(vacancy_id),
            "title": title,
            "skill_ids": list(vac_skill_ids or []),
            "vacancy_latitude": float(vlat),
            "vacancy_longitude": float(vlon),
            "url": url,
            "salary_min": smin,
            "salary_max": smax,
            "currency": cur,
            "employer_name": employer,
            "vacancy_location": vloc,
            "is_remote": bool(is_remote),
            "description": descr,
            "work_format": work_fmt,
            "wratio": wr,
            "overlap_ratio": float(overlap),
            "distance_km": float(dist_km),
            "both_ok": 1 if (pass_wratio and pass_skills) else 0,
        })

    out.sort(key=lambda x: (-x["both_ok"], -x["wratio"], -x["overlap_ratio"], x["distance_km"]))
    return out

def _feed_state_key(chat_id: int, slot: int) -> str:
    return f"feed:{chat_id}:{slot}"

def _fav_state_key(chat_id: int, slot: int) -> str:
    return f"fav:{chat_id}:{slot}"

async def _save_state(state: FSMContext, key: str, items: List[int], idx: int) -> None:
    await state.update_data(**{key: {"items": items, "idx": idx}})

async def _read_state(state: FSMContext, key: str) -> Dict[str, Any] | None:
    data = await state.get_data()
    return data.get(key)

@router.callback_query(F.data == "start_feed")
async def start_feed(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)

    user_id = await ensure_user(cb.from_user.id)
    profile = await get_profile_full(user_id, slot)

    if not profile or profile["profile_latitude"] is None or profile["profile_longitude"] is None:
        await cb.message.edit_text(
            "Сначала заполните профиль.",
            reply_markup=_back_only_kb()
        )
        await cb.answer()
        return

    profile["user_id"] = user_id
    profile["slot"] = slot

    ring = await _try_expand_until_found(profile)
    if not ring:
        near_only = not profile["consider_other_locations"]
        await safe_edit_text(cb.message, _no_results_text(near_only), _no_results_kb())
        await cb.answer()
        return

    items = [r["vacancy_id"] for r in ring]
    key = _feed_state_key(chat_id, slot)
    await _save_state(state, key, items, 0)
    await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
    await cb.answer()

@router.callback_query(F.data == "feed:retry")
async def feed_retry(cb: types.CallbackQuery, state: FSMContext):
    await start_feed(cb, state)

async def _try_expand_until_found(profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    step = int(profile["radius_step"])
    while True:
        ring = await _build_ring_candidates(profile=profile)
        if ring:
            return ring

        if not profile["consider_other_locations"] and step >= 1:
            return []
        else:
            if (RING_KM * (2 ** step)) > 20000:
                return []

        step = await bump_radius_step(profile["profile_id"], profile["consider_other_locations"])
        profile["radius_step"] = step


async def _render_current_card(
    msg: types.Message,
    state: FSMContext,
    ring: List[Dict[str, Any]] | None,
    idx: int,
    profile: Dict[str, Any] | None = None,
):
    chat_id = msg.chat.id
    slot = get_active_slot(chat_id)
    key = _feed_state_key(chat_id, slot)

    if profile is None:
        user_id = await ensure_user(msg.from_user.id)
        profile = await get_profile_full(user_id, slot)
        if not profile:
            await msg.edit_text("Сначала заполни профиль.", reply_markup=_no_results_kb())
            return

    if ring is None:
        st = await _read_state(state, key)
        if not st:
            await msg.edit_text("Истекла сессия ленты.", reply_markup=_no_results_kb())
            return
        items = st.get("items") or []
        if not (0 <= idx < len(items)):
            await msg.edit_text("Вакансии закончились.", reply_markup=_no_results_kb())
            return

        vacancy_id = items[idx]
        async with dbpool().connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT v.vacancy_id, v.title, v.skill_ids, v.vacancy_latitude, v.vacancy_longitude,
                           v.url, v.salary_min, v.salary_max, v.currency, v.employer_name,
                           v.vacancy_location, v.is_remote, v.description, v.work_format
                    FROM vacancies v
                    WHERE v.vacancy_id = %s
                    """,
                    (vacancy_id,),
                )
                row = await cur.fetchone()
                if not row:
                    await msg.edit_text("Эта вакансия больше недоступна.", reply_markup=_no_results_kb())
                    return
                (vid, title, sks, vlat, vlon, url, smin, smax, curc, employer, vloc, is_remote, descr, work_fmt) = row

        wr = int(round(fuzz.WRatio(_normalize(profile["profile_title"]), _normalize(title))))
        dist = haversine_km(float(profile["profile_latitude"]), float(profile["profile_longitude"]), float(vlat), float(vlon))
        overlap = _skill_overlap_ratio(profile.get("skill_ids") or [], sks or [])
        ring = [{
            "vacancy_id": int(vid),
            "title": title,
            "skill_ids": list(sks or []),
            "vacancy_latitude": float(vlat),
            "vacancy_longitude": float(vlon),
            "url": url,
            "salary_min": smin,
            "salary_max": smax,
            "currency": curc,
            "employer_name": employer,
            "vacancy_location": vloc,
            "is_remote": bool(is_remote),
            "description": descr,
            "work_format": work_fmt,
            "wratio": wr,
            "overlap_ratio": float(overlap),
            "distance_km": float(dist),
        }]

    v = ring[0]

    async with dbpool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT is_liked FROM viewed_vacancies WHERE profile_id = %s AND vacancy_id = %s",
                (profile["profile_id"], v["vacancy_id"]),
            )
            row = await cur.fetchone()
            fav = bool(row[0]) if row else False

    kb = _feed_kb(v["url"], fav=fav)
    await safe_edit_text(msg, _format_card(v), kb)


@router.callback_query(F.data == "feed:skip")
async def feed_skip(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)
    key = _feed_state_key(chat_id, slot)
    st = await _read_state(state, key)

    user_id = await ensure_user(cb.from_user.id)
    profile = await get_profile_full(user_id, slot)
    if not profile:
        await safe_edit_text(cb.message, "Сначала заполните профиль.", _no_results_kb())
        await cb.answer()
        return

    if not st:
        ring = await _try_expand_until_found(profile)
        if not ring:
            await safe_edit_text(cb.message, "Подходящих вакансий больше нет.", _no_results_kb())
            await cb.answer()
            return
        items = [r["vacancy_id"] for r in ring]
        await _save_state(state, key, items, 0)
        await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
        await cb.answer()
        return

    items: List[int] = st.get("items", [])
    idx = int(st.get("idx", 0))

    if not (0 <= idx < len(items)):
        ring = await _try_expand_until_found(profile)
        if not ring:
            await safe_edit_text(cb.message, "Подходящих вакансий больше нет.", _no_results_kb())
            await cb.answer()
            return
        items = [r["vacancy_id"] for r in ring]
        await _save_state(state, key, items, 0)
        await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
        await cb.answer()
        return

    vacancy_id = items[idx]
    await upsert_view(profile_id=profile["profile_id"], vacancy_id=vacancy_id, is_liked=False)

    if idx + 1 < len(items):
        st["idx"] = idx + 1
        await _save_state(state, key, items, st["idx"])
        await _render_current_card(cb.message, state, None, st["idx"], profile=profile)
        await cb.answer()
        return

    ring = await _try_expand_until_found(profile)
    if not ring:
        await safe_edit_text(cb.message, "Подходящих вакансий больше нет.", _no_results_kb())
        await cb.answer()
        return

    new_items = [r["vacancy_id"] for r in ring]
    await _save_state(state, key, new_items, 0)
    await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
    await cb.answer()


@router.callback_query(F.data == "feed:like")
async def feed_like(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)
    key = _feed_state_key(chat_id, slot)
    st = await _read_state(state, key)

    user_id = await ensure_user(cb.from_user.id)
    profile = await get_profile_full(user_id, slot)
    if not profile:
        await safe_edit_text(cb.message, "Сначала заполните профиль.", _no_results_kb())
        await cb.answer()
        return

    if not st or not st.get("items"):
        ring = await _try_expand_until_found(profile)
        if not ring:
            await safe_edit_text(cb.message, "Подходящих вакансий больше нет.", _no_results_kb())
            await cb.answer()
            return
        items = [r["vacancy_id"] for r in ring]
        await _save_state(state, key, items, 0)
        await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
        await cb.answer()
        return

    items: list[int] = st["items"]
    idx = int(st.get("idx", 0))
    if not (0 <= idx < len(items)):
        ring = await _try_expand_until_found(profile)
        if not ring:
            await safe_edit_text(cb.message, "Подходящих вакансий больше нет.", _no_results_kb())
            await cb.answer()
            return
        items = [r["vacancy_id"] for r in ring]
        await _save_state(state, key, items, 0)
        await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
        await cb.answer()
        return

    vacancy_id = items[idx]
    await upsert_view(profile_id=profile["profile_id"], vacancy_id=vacancy_id, is_liked=True)

    if idx + 1 < len(items):
        st["idx"] = idx + 1
        await _save_state(state, key, items, st["idx"])
        await _render_current_card(cb.message, state, None, st["idx"], profile=profile)
        await cb.answer()
        return

    ring = await _try_expand_until_found(profile)
    if not ring:
        await safe_edit_text(cb.message, "Подходящих вакансий больше нет.", _no_results_kb())
        await cb.answer()
        return

    new_items = [r["vacancy_id"] for r in ring]
    await _save_state(state, key, new_items, 0)
    await _render_current_card(cb.message, state, ring, idx=0, profile=profile)
    await cb.answer()

async def _render_fav(msg: types.Message, state: FSMContext, idx: int):
    chat_id = msg.chat.id
    slot = get_active_slot(chat_id)
    key = _fav_state_key(chat_id, slot)
    st = await _read_state(state, key)

    if not st or not st.get("items"):
        await msg.edit_text("Избранное пусто.", reply_markup=_back_only_kb())
        return

    items: list[int] = st["items"]
    n = len(items)
    if n == 0:
        await msg.edit_text("Избранное пусто.", reply_markup=_back_only_kb())
        return

    idx = idx % n
    vacancy_id = items[idx]

    user_id = await ensure_user(msg.from_user.id)
    profile = await get_profile_full(user_id, slot)

    if profile:
        await upsert_view(profile_id=profile["profile_id"], vacancy_id=vacancy_id, is_liked=True)
        new_items = await get_favorites(profile["profile_id"])
        try:
            new_idx = new_items.index(vacancy_id)
        except ValueError:
            new_items = [v for v in new_items if v != vacancy_id]
            new_idx = 0 if new_items else 0
        await _save_state(state, key, new_items, new_idx)
        items = new_items
        idx = new_idx
        n = len(items)
        if n == 0:
            await msg.edit_text("Избранное пусто.", reply_markup=_back_only_kb())
            return
        vacancy_id = items[idx]

    async with dbpool().connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            SELECT vacancy_id, title, skill_ids, vacancy_latitude, vacancy_longitude,
                   url, salary_min, salary_max, currency, employer_name,
                   vacancy_location, is_remote, description, work_format
            FROM vacancies
            WHERE vacancy_id = %s
            """,
            (vacancy_id,),
        )
        row = await cur.fetchone()

    if not row:
        if profile:
            items = [v for v in items if v != vacancy_id]
            await _save_state(state, key, items, idx % max(1, len(items)) if items else 0)
        await msg.edit_text("Эта вакансия была удалена.", reply_markup=_back_only_kb())
        return

    (vid, title, sks, vlat, vlon, url, smin, smax, curc, employer, vloc, is_remote, descr, work_fmt) = row
    v = {
        "vacancy_id": int(vid),
        "title": title,
        "skill_ids": list(sks or []),
        "vacancy_latitude": float(vlat) if vlat is not None else None,
        "vacancy_longitude": float(vlon) if vlon is not None else None,
        "url": url,
        "salary_min": smin,
        "salary_max": smax,
        "currency": curc,
        "employer_name": employer,
        "vacancy_location": vloc,
        "is_remote": bool(is_remote),
        "description": descr,
        "work_format": work_fmt,
        "wratio": None,
        "overlap_ratio": None,
        "distance_km": None,
    }
    has_prev = len(items) > 1
    has_next = len(items) > 1
    kb = _favorites_kb(url, has_prev=has_prev, has_next=has_next)
    await safe_edit_text(msg, _format_card(v), kb)

async def start_favorites(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)
    key = _fav_state_key(chat_id, slot)

    user_id = await ensure_user(cb.from_user.id)
    profile = await get_profile_full(user_id, slot)
    if not profile:
        await cb.message.edit_text("Сначала заполните профиль.", reply_markup=_back_only_kb())
        await cb.answer()
        return

    fav_ids = await get_favorites(profile["profile_id"])
    if not fav_ids:
        await cb.message.edit_text("Избранное пусто.", reply_markup=_back_only_kb())
        await cb.answer()
        return

    await _save_state(state, key, fav_ids, 0)
    await _render_fav(cb.message, state, 0)
    await cb.answer()

@router.callback_query(F.data == "fav:next")
async def fav_next(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)
    key = _fav_state_key(chat_id, slot)

    st = await _read_state(state, key)
    if not st or not st.get("items"):
        await cb.answer("Избранное пусто.")
        return

    items: list[int] = st["items"]
    idx = (int(st.get("idx", 0)) + 1) % len(items)
    await _save_state(state, key, items, idx)
    await _render_fav(cb.message, state, idx)
    await cb.answer()


@router.callback_query(F.data == "fav:prev")
async def fav_prev(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)
    key = _fav_state_key(chat_id, slot)

    st = await _read_state(state, key)
    if not st or not st.get("items"):
        await cb.answer("Избранное пусто.")
        return

    items: list[int] = st["items"]
    idx = (int(st.get("idx", 0)) - 1) % len(items)
    await _save_state(state, key, items, idx)
    await _render_fav(cb.message, state, idx)
    await cb.answer()

@router.callback_query(F.data == "fav:remove")
async def fav_remove(cb: types.CallbackQuery, state: FSMContext):
    chat_id = cb.message.chat.id
    slot = get_active_slot(chat_id)
    key = _fav_state_key(chat_id, slot)

    st = await _read_state(state, key)
    if not st or not st.get("items"):
        await cb.answer("Избранное пусто.")
        return

    items: list[int] = st["items"]
    idx = int(st["idx"]) % len(items)
    vacancy_id = items[idx]

    user_id = await ensure_user(cb.from_user.id)
    profile = await get_profile_full(user_id, slot)
    if profile:
        await remove_from_favorites(profile["profile_id"], vacancy_id)

    items.pop(idx)
    if not items:
        await cb.message.edit_text("Избранное пусто.", reply_markup=_back_only_kb())
        await cb.answer("Удалено")
        return

    new_idx = idx % len(items)
    await _save_state(state, key, items, new_idx)
    await _render_fav(cb.message, state, new_idx)
    await cb.answer("Удалено")

def _back_only_kb() -> types.InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="↩️ К профилю", callback_data="back_to_profile")
    b.adjust(1)
    return b.as_markup()

@router.callback_query(F.data == "fav:none")
async def fav_none(cb: types.CallbackQuery):
    await cb.answer()
