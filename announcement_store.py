"""Guild-isolated announcement storage with atomic, fail-safe transactions."""

import copy
import logging
import threading

from storage_paths import data_path

from safe_json import JsonStoreError, atomic_write, load_object

logger = logging.getLogger("noscape-bot-3")
CONFIG_FILE = data_path("annonce_config.json")
_LOCK = threading.RLock()


def _normalize(data: object) -> dict:
    if not isinstance(data, dict):
        raise JsonStoreError(f"Invalid announcement configuration structure in {CONFIG_FILE}")
    announcements = data.get("announcements")
    if not isinstance(announcements, list):
        raise JsonStoreError(f"Invalid announcements structure in {CONFIG_FILE}")
    clean = []
    seen_ids = set()
    for index, item in enumerate(announcements):
        if not isinstance(item, dict):
            raise JsonStoreError(
                f"Invalid announcement entry at index {index} in {CONFIG_FILE}"
            )
        guild_id = item.get("guild_id")
        announcement_id = item.get("id")
        if (
            isinstance(guild_id, bool)
            or not isinstance(guild_id, int)
            or guild_id <= 0
            or isinstance(announcement_id, bool)
            or not isinstance(announcement_id, int)
            or announcement_id < 1
        ):
            raise JsonStoreError(
                f"Invalid guild or announcement ID at index {index} in {CONFIG_FILE}"
            )
        identity = (guild_id, announcement_id)
        if identity in seen_ids:
            raise JsonStoreError(
                f"Duplicate announcement ID {announcement_id} for guild {guild_id} in {CONFIG_FILE}"
            )
        seen_ids.add(identity)
        clean.append(item)
    return {"announcements": clean}


def _load_unlocked() -> dict:
    if CONFIG_FILE.is_symlink():
        raise JsonStoreError(f"Refusing to read announcement configuration through a symbolic link: {CONFIG_FILE}")
    data = load_object(CONFIG_FILE, {"announcements": []})
    return _normalize(data)


def _save_unlocked(data: dict) -> bool:
    try:
        if CONFIG_FILE.is_symlink():
            raise JsonStoreError(
                f"Refusing to replace announcement configuration through a symbolic link: {CONFIG_FILE}"
            )
        atomic_write(CONFIG_FILE, _normalize(data))
        return True
    except JsonStoreError:
        logger.exception("Unable to atomically save announcement configuration.")
        return False


def load() -> dict:
    with _LOCK:
        return _load_unlocked()


def save(data: dict) -> bool:
    with _LOCK:
        return _save_unlocked(data)


def transaction(mutator) -> tuple[bool, object]:
    with _LOCK:
        data = _load_unlocked()
        working = copy.deepcopy(data)
        result = mutator(working)
        if not _save_unlocked(working):
            return False, None
        data.clear()
        data.update(working)
        return True, result


def for_guild(data: dict, guild_id: int) -> list[dict]:
    return [a for a in _normalize(data)["announcements"] if a["guild_id"] == guild_id]


def find(data: dict, guild_id: int, announcement_id: int) -> dict | None:
    return next((a for a in for_guild(data, guild_id) if a["id"] == announcement_id), None)


def next_id(data: dict, guild_id: int) -> int:
    return max((a["id"] for a in for_guild(data, guild_id)), default=0) + 1


def add(data: dict, announcement: dict) -> dict:
    guild_id = announcement["guild_id"]
    announcement = dict(announcement)
    announcement["id"] = next_id(data, guild_id)
    data.setdefault("announcements", []).append(announcement)
    return announcement


def remove(data: dict, guild_id: int, announcement_id: int) -> bool:
    announcement = find(data, guild_id, announcement_id)
    if not announcement:
        return False
    data["announcements"].remove(announcement)
    return True
