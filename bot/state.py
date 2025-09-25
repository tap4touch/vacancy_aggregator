from typing import Dict

LAST_MAIN_MSG_ID: Dict[int, int] = {}
ACTIVE_SLOT: Dict[int, int] = {}

def get_active_slot(chat_id: int) -> int:
    return ACTIVE_SLOT.get(chat_id, 1)

def set_active_slot(chat_id: int, slot: int) -> None:
    ACTIVE_SLOT[chat_id] = slot

