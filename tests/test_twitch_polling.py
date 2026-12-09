"""Batching and failure handling of Twitch polling."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import integration_config
from cogs import twitch as twitch_module
from cogs.twitch import TwitchCog

CREDENTIALS = ("client-id-123", "client-secret-123")


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status = status
        self._payload = payload or {}

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Records Helix calls; live maps login -> truthy marker."""

    def __init__(self, live=None, status=200, stream_ids=None):
        self.live = live or {}
        self.status = status
        self.stream_ids = stream_ids or {}
        self.get_calls = []
        self.post_calls = 0

    def post(self, url, params=None):
        self.post_calls += 1
        return FakeResponse(200, {"access_token": f"token-{self.post_calls}", "expires_in": 3600})

    def get(self, url, headers=None, params=None):
        self.get_calls.append(params)
        logins = [value for key, value in params if key == "user_login"]
        data = [
            {
                "user_login": login,
                "title": f"title {login}",
                "game_name": "game",
                "id": self.stream_ids.get(login),
            }
            for login in logins
            if login in self.live
        ]
        return FakeResponse(self.status, {"data": data})


def make_cog():
    cog = TwitchCog.__new__(TwitchCog)
    cog.bot = SimpleNamespace()
    cog._tokens = {}
    cog._stream_cache = {}
    cog._backoff_until = {}
    cog._pending_state_updates = {}
    return cog


def use_credentials(monkeypatch):
    monkeypatch.setattr(
        integration_config,
        "get_twitch_credentials",
        lambda guild_id: CREDENTIALS,
    )


def test_stream_credentials_are_loaded_off_event_loop(monkeypatch):
    import threading

    loop_thread = threading.get_ident()
    observed = []

    def get_credentials(guild_id):
        observed.append(threading.get_ident())
        return CREDENTIALS

    monkeypatch.setattr(integration_config, "get_twitch_credentials", get_credentials)
    cog = make_cog()

    asyncio.run(cog._get_streams(FakeSession(), 1, ["streamer"]))

    assert observed
    assert all(thread_id != loop_thread for thread_id in observed)


def test_channels_are_checked_in_requests_of_at_most_100(monkeypatch):
    use_credentials(monkeypatch)
    cog = make_cog()
    logins = [f"streamer{i}" for i in range(250)]
    session = FakeSession(live={"streamer3": True, "streamer120": True, "streamer249": True})

    result = asyncio.run(cog._get_streams(session, 1, logins))

    sizes = [
        sum(1 for key, _ in params if key == "user_login")
        for params in session.get_calls
    ]
    assert sizes == [100, 100, 50]
    assert len(result) == 250
    assert {
        login for login, stream in result.items() if stream
    } == {"streamer3", "streamer120", "streamer249"}
    assert result["streamer3"]["title"] == "title streamer3"
    assert result["streamer4"] is None


def test_fresh_results_are_served_from_cache(monkeypatch):
    use_credentials(monkeypatch)
    cog = make_cog()
    session = FakeSession(live={"a": True})

    asyncio.run(cog._get_streams(session, 1, ["a", "b"]))
    again = asyncio.run(cog._get_streams(session, 1, ["a", "b"]))

    assert len(session.get_calls) == 1
    assert again["a"]["streamer"] == "a"
    assert again["b"] is None


def test_api_error_is_unknown_not_offline(monkeypatch):
    use_credentials(monkeypatch)
    cog = make_cog()

    result = asyncio.run(cog._get_streams(FakeSession(status=500), 1, ["a", "b"]))

    assert result == {}
    assert cog._stream_cache == {}


def test_rate_limit_backs_off_every_channel_for_that_credential(monkeypatch):
    use_credentials(monkeypatch)
    cog = make_cog()
    session = FakeSession(status=429)

    assert asyncio.run(cog._get_streams(session, 1, ["a"])) == {}
    assert asyncio.run(cog._get_streams(session, 1, ["b"])) == {}
    assert len(session.get_calls) == 1


def make_loop_cog(session):
    cog = make_cog()
    cog._get_session = AsyncMock(return_value=session)
    cog._send_announcement = AsyncMock(return_value=SimpleNamespace(id=555))
    cog._update_announcement_message = AsyncMock(return_value=True)
    return cog


def run_poll(monkeypatch, announcements, session, replacement=None):
    use_credentials(monkeypatch)
    saved = {}
    persisted = [dict(item) for item in announcements]
    replacement_applied = False

    def transaction(mutator):
        nonlocal replacement_applied
        data = {"announcements": [dict(item) for item in persisted]}
        if replacement and not replacement_applied:
            data["announcements"][0].update(replacement)
            replacement_applied = True
        mutator(data)
        persisted[:] = data["announcements"]
        saved["data"] = {"announcements": [dict(item) for item in persisted]}
        return True, None

    monkeypatch.setattr(
        twitch_module.store,
        "load",
        lambda: {"announcements": [dict(item) for item in persisted]},
    )
    monkeypatch.setattr(twitch_module.store, "transaction", transaction)
    cog = make_loop_cog(session)
    asyncio.run(TwitchCog.twitch_task.coro(cog))
    return cog, saved.get("data")


def announcement(**extra):
    base = {
        "id": 1,
        "guild_id": 7,
        "type": "twitch",
        "channel_id": 9,
        "source_url": "https://twitch.tv/streamer",
        "message": "{streamer} live",
    }
    base.update(extra)
    return base


def test_api_failure_does_not_reset_live_state_or_reannounce(monkeypatch):
    rows = [
        announcement(
            was_live=True,
            discord_message_id=42,
            last_title="t",
            last_game="g",
        )
    ]

    cog, saved = run_poll(monkeypatch, rows, FakeSession(status=500))

    assert saved is None
    cog._send_announcement.assert_not_awaited()


def test_going_live_announces_once_and_records_message(monkeypatch):
    rows = [announcement(was_live=False)]

    cog, saved = run_poll(monkeypatch, rows, FakeSession(live={"streamer": True}))

    cog._send_announcement.assert_awaited_once()
    item = saved["announcements"][0]
    assert item["was_live"] is True
    assert item["discord_message_id"] == 555


def test_going_offline_resets_state(monkeypatch):
    rows = [
        announcement(
            was_live=True,
            stream_id="old-stream",
            discord_message_id=42,
            last_title="t",
            last_game="g",
        )
    ]

    _, saved = run_poll(monkeypatch, rows, FakeSession(live={}))

    item = saved["announcements"][0]
    assert item["was_live"] is False
    assert item["stream_id"] is None
    assert item["discord_message_id"] is None


def test_new_twitch_session_is_announced_after_bot_downtime(monkeypatch):
    rows = [
        announcement(
            was_live=True,
            stream_id="old-stream",
            discord_message_id=42,
            last_title="old title",
            last_game="old game",
        )
    ]

    cog, saved = run_poll(
        monkeypatch,
        rows,
        FakeSession(live={"streamer": True}, stream_ids={"streamer": "new-stream"}),
    )

    cog._send_announcement.assert_awaited_once()
    item = saved["announcements"][0]
    assert item["was_live"] is True
    assert item["stream_id"] == "new-stream"
    assert item["discord_message_id"] == 555


def test_legacy_live_announcement_adopts_stream_id_without_duplicate(monkeypatch):
    rows = [announcement(was_live=True, discord_message_id=42)]

    cog, saved = run_poll(
        monkeypatch,
        rows,
        FakeSession(live={"streamer": True}, stream_ids={"streamer": "current-stream"}),
    )

    cog._send_announcement.assert_not_awaited()
    assert saved["announcements"][0]["stream_id"] == "current-stream"


def test_announcements_sharing_a_channel_use_a_single_lookup(monkeypatch):
    rows = [
        announcement(id=1, was_live=False),
        announcement(id=2, was_live=False),
    ]
    session = FakeSession(live={"streamer": True})

    cog, _ = run_poll(monkeypatch, rows, session)

    assert len(session.get_calls) == 1
    assert cog._send_announcement.await_count == 2


def test_same_credentials_across_guilds_share_a_batched_lookup(monkeypatch):
    monkeypatch.setattr(
        integration_config,
        "get_twitch_credentials",
        lambda guild_id: CREDENTIALS,
    )
    rows = [
        announcement(id=1, guild_id=7, was_live=False),
        announcement(id=2, guild_id=8, was_live=False),
    ]
    session = FakeSession(live={"streamer": True})

    cog, _ = run_poll(monkeypatch, rows, session)

    assert len(session.get_calls) == 1
    assert cog._send_announcement.await_count == 2


def test_stale_poll_does_not_update_replacement_with_reused_id(monkeypatch):
    rows = [announcement(was_live=False)]

    _, saved = run_poll(
        monkeypatch,
        rows,
        FakeSession(live={"streamer": True}),
        replacement={"source_url": "https://twitch.tv/another-streamer"},
    )

    item = saved["announcements"][0]
    assert item["source_url"] == "https://twitch.tv/another-streamer"
    assert item["was_live"] is False
    assert "discord_message_id" not in item



def test_first_observed_live_stream_is_baselined_without_announcement(monkeypatch):
    rows = [announcement()]

    cog, saved = run_poll(monkeypatch, rows, FakeSession(live={"streamer": True}))

    cog._send_announcement.assert_not_awaited()
    item = saved["announcements"][0]
    assert item["was_live"] is True
    assert "discord_message_id" not in item


def test_persisted_live_state_prevents_duplicate_after_restart(monkeypatch):
    use_credentials(monkeypatch)
    persisted = [announcement(was_live=False)]
    sends = []

    async def send(item, stream):
        sends.append(item["id"])
        return SimpleNamespace(id=900 + len(sends))

    monkeypatch.setattr(TwitchCog, "_send_announcement", send)

    def transaction(mutator):
        data = {"announcements": [dict(item) for item in persisted]}
        mutator(data)
        persisted[:] = data["announcements"]
        return True, None

    monkeypatch.setattr(twitch_module.store, "load", lambda: {
        "announcements": [dict(item) for item in persisted]
    })
    monkeypatch.setattr(twitch_module.store, "transaction", transaction)

    for _ in range(2):
        cog = make_loop_cog(FakeSession(live={"streamer": True}))
        cog._send_announcement = AsyncMock(side_effect=send)
        asyncio.run(TwitchCog.twitch_task.coro(cog))

    assert sends == [1]
    assert persisted[0]["was_live"] is True
    assert persisted[0]["discord_message_id"] == 901


def test_unauthorized_token_response_is_not_cached(monkeypatch):
    use_credentials(monkeypatch)
    cog = make_cog()
    session = FakeSession(status=401)

    result = asyncio.run(cog._get_streams(session, 1, ["streamer"]))

    assert result == {}
    assert cog._stream_cache == {}



def test_unauthorized_stream_response_invalidates_token_for_next_poll(monkeypatch):
    use_credentials(monkeypatch)
    cog = make_cog()
    session = FakeSession(status=401, live={"streamer": True})

    assert asyncio.run(cog._get_streams(session, 1, ["streamer"])) == {}
    assert len(cog._tokens) == 0

    session.status = 200
    result = asyncio.run(cog._get_streams(session, 1, ["streamer"]))

    assert session.post_calls == 2
    assert result["streamer"]["streamer"] == "streamer"

def test_stale_poll_does_not_persist_state_after_message_template_edit(monkeypatch):
    rows = [announcement(was_live=False, message="Old: {streamer}")]
    cog, saved = run_poll(
        monkeypatch,
        rows,
        FakeSession(live={"streamer": True}),
        replacement={"message": "New: {streamer}"},
    )

    cog._send_announcement.assert_awaited_once()
    item = saved["announcements"][0]
    assert item["message"] == "New: {streamer}"
    assert item["was_live"] is False
    assert "discord_message_id" not in item


def test_failed_discord_announcement_does_not_mark_stream_as_live(monkeypatch):
    use_credentials(monkeypatch)
    session = FakeSession(live={"streamer": True})
    cog = make_loop_cog(session)
    cog._send_announcement = AsyncMock(return_value=None)
    monkeypatch.setattr(
        twitch_module.store,
        "load",
        lambda: {"announcements": [announcement(was_live=False)]},
    )
    transaction = Mock()
    monkeypatch.setattr(twitch_module.store, "transaction", transaction)

    asyncio.run(TwitchCog.twitch_task.coro(cog))

    cog._send_announcement.assert_awaited_once()
    transaction.assert_not_called()


def test_failed_twitch_message_edit_does_not_advance_last_metadata(monkeypatch):
    use_credentials(monkeypatch)
    row = announcement(
        was_live=True,
        discord_message_id=42,
        last_title="old title",
        last_game="old game",
        message="{streamer}: {title} ({game})",
    )
    session = FakeSession(live={"streamer": True})
    session.get = lambda url, headers=None, params=None: FakeResponse(
        200,
        {"data": [{"user_login": "streamer", "title": "new title", "game_name": "new game"}]},
    )
    cog = make_loop_cog(session)
    cog._update_announcement_message = AsyncMock(return_value=False)
    monkeypatch.setattr(twitch_module.store, "load", lambda: {"announcements": [dict(row)]})
    transaction = Mock()
    monkeypatch.setattr(twitch_module.store, "transaction", transaction)

    asyncio.run(TwitchCog.twitch_task.coro(cog))

    cog._update_announcement_message.assert_awaited_once()
    transaction.assert_not_called()


def test_successful_twitch_send_with_failed_persistence_is_retried(monkeypatch):
    use_credentials(monkeypatch)
    persisted = [announcement(was_live=False)]
    sends = []

    async def send(item, stream):
        sends.append(item["id"])
        return SimpleNamespace(id=900 + len(sends))

    monkeypatch.setattr(
        twitch_module.store,
        "load",
        lambda: {"announcements": [dict(persisted[0])]},
    )
    monkeypatch.setattr(twitch_module.store, "transaction", lambda mutator: (False, None))

    for _ in range(2):
        cog = make_loop_cog(FakeSession(live={"streamer": True}))
        cog._send_announcement = AsyncMock(side_effect=send)
        asyncio.run(TwitchCog.twitch_task.coro(cog))

    assert sends == [1, 1]
    assert persisted[0]["was_live"] is False



def test_failed_state_write_retries_without_duplicate_announcement(monkeypatch):
    use_credentials(monkeypatch)
    rows = [announcement(was_live=False)]
    persisted = {"announcements": [dict(item) for item in rows]}
    writes = {"count": 0}
    sends = AsyncMock(return_value=SimpleNamespace(id=777))

    monkeypatch.setattr(twitch_module.store, "load", lambda: {
        "announcements": [dict(item) for item in persisted["announcements"]]
    })

    def transaction(mutator):
        writes["count"] += 1
        if writes["count"] == 1:
            return False, None
        mutator(persisted)
        return True, None

    monkeypatch.setattr(twitch_module.store, "transaction", transaction)
    cog = make_loop_cog(FakeSession(live={"streamer": True}))
    cog._send_announcement = sends

    asyncio.run(TwitchCog.twitch_task.coro(cog))
    assert sends.await_count == 1
    assert (7, 1) in cog._pending_state_updates

    asyncio.run(TwitchCog.twitch_task.coro(cog))
    assert sends.await_count == 1
    assert persisted["announcements"][0]["was_live"] is True
    assert persisted["announcements"][0]["discord_message_id"] == 777
    assert cog._pending_state_updates == {}



def test_twitch_state_is_checkpointed_before_next_announcement(monkeypatch):
    use_credentials(monkeypatch)
    rows = [
        announcement(id=1, was_live=False),
        announcement(id=2, was_live=False),
    ]
    persisted = [dict(item) for item in rows]
    send_count = {"value": 0}

    monkeypatch.setattr(
        twitch_module.store,
        "load",
        lambda: {"announcements": [dict(item) for item in persisted]},
    )

    def transaction(mutator):
        data = {"announcements": [dict(item) for item in persisted]}
        mutator(data)
        persisted[:] = data["announcements"]
        return True, None

    monkeypatch.setattr(twitch_module.store, "transaction", transaction)
    cog = make_loop_cog(FakeSession(live={"streamer": True}))

    async def send(item, stream):
        send_count["value"] += 1
        if send_count["value"] == 2:
            assert persisted[0]["was_live"] is True
            assert persisted[0]["discord_message_id"] == 556
        return SimpleNamespace(id=555 + send_count["value"])

    cog._send_announcement = send
    asyncio.run(TwitchCog.twitch_task.coro(cog))

    assert [item["was_live"] for item in persisted] == [True, True]
    assert [item["discord_message_id"] for item in persisted] == [556, 557]
