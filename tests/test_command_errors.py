"""User-facing prefix-command error handling tests."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord.ext import commands

from command_errors import handle_command_error


def make_context():
    return SimpleNamespace(
        command=SimpleNamespace(qualified_name="create_annonce"),
        send=AsyncMock(),
    )


def test_max_concurrency_returns_actionable_message():
    ctx = make_context()
    error = commands.MaxConcurrencyReached(1, commands.BucketType.user)

    asyncio.run(handle_command_error(ctx, error))

    ctx.send.assert_awaited_once()
    assert "already have an announcement setup in progress" in ctx.send.await_args.args[0]


def test_missing_permissions_returns_safe_message():
    ctx = make_context()
    error = commands.MissingPermissions(["administrator"])

    asyncio.run(handle_command_error(ctx, error))

    ctx.send.assert_awaited_once()
    assert "permissions required" in ctx.send.await_args.args[0]


def test_unknown_command_is_ignored():
    ctx = make_context()

    asyncio.run(handle_command_error(ctx, commands.CommandNotFound("n!typo")))

    ctx.send.assert_not_awaited()


def test_unexpected_error_is_logged_without_exception_text(caplog):
    ctx = make_context()
    error = RuntimeError("sensitive user supplied value")

    with caplog.at_level(logging.ERROR, logger="noscape-bot-3"):
        asyncio.run(handle_command_error(ctx, error))

    ctx.send.assert_awaited_once()
    assert "sensitive user supplied value" not in caplog.text
    assert "RuntimeError" in caplog.text
