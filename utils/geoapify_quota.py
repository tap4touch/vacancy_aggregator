import os
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Dict

LOG = logging.getLogger("geoapify_quota")
MSK = ZoneInfo("Europe/Moscow")

ROOT = Path(__file__).resolve().parent.parent
INFO_PATH = ROOT / "scrapers" / "scrapers_info.json"

DEFAULTS = {
    "geoapify_usage_date": None,
    "geoapify_usage_hh": 0,
    "geoapify_soft_cap_hh": 2000,
    "geoapify_usage_sj": 0,
    "geoapify_soft_cap_sj": 950,
    "geoapify_usage_user": 0,
    "geoapify_soft_cap_user": 50,
    "hh_last_run": None,
    "sj_last_run": None,
}

class GeoapifyLimitReached(Exception):
    pass

def _today_str() -> str:
    return datetime.now(MSK).date().isoformat()

def _ensure_dir():
    INFO_PATH.parent.mkdir(parents=True, exist_ok=True)

def _atomic_write(path: Path, data: Dict):
    _ensure_dir()
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def _load() -> Dict:
    _ensure_dir()
    if not INFO_PATH.exists():
        data = DEFAULTS.copy()
        data["geoapify_usage_date"] = _today_str()
        _atomic_write(INFO_PATH, data)
        return data
    try:
        with open(INFO_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        bak = INFO_PATH.with_suffix(f".bak-{int(datetime.now().timestamp())}")
        try:
            os.replace(INFO_PATH, bak)
            LOG.warning("geoapify_quota: corrupted json moved to %s", bak.name)
        except Exception:
            pass
        data = DEFAULTS.copy()
        data["geoapify_usage_date"] = _today_str()
        _atomic_write(INFO_PATH, data)
        return data

    today = _today_str()
    if data.get("geoapify_usage_date") != today:
        data["geoapify_usage_date"] = today
        for key in ("geoapify_usage_hh", "geoapify_usage_sj", "geoapify_usage_user"):
            data[key] = 0
        _atomic_write(INFO_PATH, data)

    for k, v in DEFAULTS.items():
        data.setdefault(k, v)
    return data

def _save(data: Dict):
    _atomic_write(INFO_PATH, data)

def can_use(bucket: str, need: int = 1) -> bool:
    data = _load()
    key_usage = f"geoapify_usage_{bucket}"
    key_soft = f"geoapify_soft_cap_{bucket}"
    return int(data.get(key_usage, 0)) + int(need) <= int(data.get(key_soft, 0))

def require(bucket: str, need: int = 1):
    if not can_use(bucket, need):
        raise GeoapifyLimitReached(f"{bucket} soft-cap reached")

def count(bucket: str, used: int = 1):
    data = _load()
    key_usage = f"geoapify_usage_{bucket}"
    data[key_usage] = int(data.get(key_usage, 0)) + int(used)
    _save(data)

def set_last_run(source: str):
    now = datetime.now(MSK).isoformat(timespec="seconds")
    data = _load()
    if source == "hh":
        data["hh_last_run"] = now
    elif source == "sj":
        data["sj_last_run"] = now
    else:
        LOG.warning("set_last_run: unknown source=%r", source)
        return
    _save(data)
