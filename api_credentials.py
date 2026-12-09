"""Persistent, guild-isolated storage for per-server API credentials."""

import copy
import errno
import os
import stat
import threading

from storage_paths import data_path

from safe_json import JsonStoreError, atomic_write, load_object

CONFIG_FILE = data_path("api_credentials.json")
_LOCK = threading.RLock()
_CACHE: tuple[tuple[str, tuple[int, int, int] | None], dict] | None = None


def _signature() -> tuple[int, int, int] | None:
    if CONFIG_FILE.is_symlink():
        raise JsonStoreError(f"Refusing to read API credentials through a symbolic link: {CONFIG_FILE}")
    try:
        stat = CONFIG_FILE.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _cached_view() -> dict[str, dict[str, dict[str, str]]]:
    """Return a validated cached view, refreshing it when the backing file changes."""
    global _CACHE
    key = (str(CONFIG_FILE), _signature())
    if _CACHE is not None and _CACHE[0] == key:
        return _CACHE[1]
    clean = _read_file()
    _CACHE = ((str(CONFIG_FILE), _signature()), clean)
    return clean


def _load_unlocked() -> dict[str, dict[str, dict[str, str]]]:
    """Return an isolated mutable copy for credential updates."""
    return copy.deepcopy(_cached_view())


def _restrict_file_permissions() -> None:
    """Restrict the existing credential file without following a swapped symlink."""
    if os.name == "nt":
        return
    fd: int | None = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(CONFIG_FILE, flags)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise JsonStoreError(f"Refusing to change permissions on a non-regular credential file: {CONFIG_FILE}")
        os.fchmod(fd, 0o600)
    except FileNotFoundError:
        return
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise JsonStoreError(
                f"Refusing to access API credentials through a symbolic link: {CONFIG_FILE}"
            ) from exc
        raise JsonStoreError(f"Unable to restrict API credential file permissions: {CONFIG_FILE}") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _read_file() -> dict[str, dict[str, dict[str, str]]]:
    _restrict_file_permissions()
    data = load_object(CONFIG_FILE, {})
    if not isinstance(data, dict):
        raise JsonStoreError(f"Invalid JSON structure in {CONFIG_FILE}")
    clean: dict[str, dict[str, dict[str, str]]] = {}
    for guild_id, values in data.items():
        if not isinstance(guild_id, str) or not guild_id.isdigit() or int(guild_id) <= 0:
            raise JsonStoreError(f"Invalid guild ID in API credential store: {CONFIG_FILE}")
        if not isinstance(values, dict):
            raise JsonStoreError(f"Invalid credential record for guild {guild_id}: {CONFIG_FILE}")
        platforms: dict[str, dict[str, str]] = {}
        for platform, credentials in values.items():
            if platform not in {"twitch", "youtube"} or not isinstance(credentials, dict):
                raise JsonStoreError(
                    f"Invalid {platform!r} credential record for guild {guild_id}: {CONFIG_FILE}"
                )
            expected_keys = {"client_id", "client_secret"} if platform == "twitch" else {"api_key"}
            if set(credentials) != expected_keys or not all(
                isinstance(key, str) and isinstance(value, str) and value.strip()
                and "\x00" not in value
                for key, value in credentials.items()
            ):
                raise JsonStoreError(
                    f"Invalid credential values for guild {guild_id}, platform {platform}: {CONFIG_FILE}"
                )
            platforms[platform] = dict(credentials)
        if platforms:
            clean[guild_id] = platforms
    return clean


def _save_unlocked(data: dict[str, dict[str, dict[str, str]]]) -> None:
    if CONFIG_FILE.is_symlink():
        raise JsonStoreError(f"Refusing to replace API credentials through a symbolic link: {CONFIG_FILE}")
    mode = 0o600 if os.name != "nt" else None
    global _CACHE
    _CACHE = None
    atomic_write(CONFIG_FILE, data, mode=mode)


def get(guild_id: int, platform: str) -> dict[str, str] | None:
    with _LOCK:
        values = _cached_view().get(str(guild_id), {}).get(platform)
        return copy.deepcopy(values) if isinstance(values, dict) else None


def set_credentials(guild_id: int, platform: str, credentials: dict[str, str]) -> None:
    if guild_id <= 0:
        raise ValueError("guild_id must be positive")
    if platform not in {"twitch", "youtube"}:
        raise ValueError("unsupported platform")
    expected_keys = {"client_id", "client_secret"} if platform == "twitch" else {"api_key"}
    if (
        set(credentials) != expected_keys
        or not all(
            isinstance(key, str)
            and isinstance(value, str)
            and value.strip()
            and "\x00" not in value
            for key, value in credentials.items()
        )
    ):
        raise ValueError(f"{platform} credentials must match the required non-empty fields")
    with _LOCK:
        data = _load_unlocked()
        data.setdefault(str(guild_id), {})[platform] = dict(credentials)
        _save_unlocked(data)


def remove(guild_id: int, platform: str) -> bool:
    if guild_id <= 0 or platform not in {"twitch", "youtube"}:
        return False
    with _LOCK:
        data = _load_unlocked()
        guild = data.get(str(guild_id), {})
        if platform not in guild:
            return False
        guild.pop(platform, None)
        if guild:
            data[str(guild_id)] = guild
        else:
            data.pop(str(guild_id), None)
        _save_unlocked(data)
        return True
