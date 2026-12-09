"""Guild-scoped Twitch and YouTube API credential access."""
import api_credentials


def _valid_secret(value: str, minimum: int = 8) -> bool:
    return minimum <= len(value) <= 512 and "\x00" not in value


def get_twitch_credentials(guild_id: int) -> tuple[str, str] | None:
    credentials = api_credentials.get(guild_id, "twitch") or {}
    client_id = str(credentials.get("client_id", "")).strip()
    client_secret = str(credentials.get("client_secret", "")).strip()
    if not _valid_secret(client_id) or not _valid_secret(client_secret):
        return None
    return client_id, client_secret


def get_youtube_api_key(guild_id: int) -> str | None:
    credentials = api_credentials.get(guild_id, "youtube") or {}
    key = str(credentials.get("api_key", "")).strip()
    return key if _valid_secret(key) else None


def is_configured(guild_id: int, platform: str) -> bool:
    if platform == "twitch":
        return get_twitch_credentials(guild_id) is not None
    if platform == "youtube":
        return get_youtube_api_key(guild_id) is not None
    return False
