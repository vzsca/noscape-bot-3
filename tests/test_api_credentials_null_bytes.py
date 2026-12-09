"""Reject malformed API credentials before persistence or use."""

import json

import pytest

import api_credentials
from safe_json import JsonStoreError


@pytest.mark.parametrize(
    ("platform", "credentials"),
    [
        ("youtube", {"api_key": "valid-\x00-key"}),
        ("twitch", {"client_id": "valid-client-id", "client_secret": "valid-\x00-secret"}),
        ("twitch", {"client_id": "valid-\x00-id", "client_secret": "valid-client-secret"}),
    ],
)
def test_set_credentials_rejects_null_bytes(tmp_path, monkeypatch, platform, credentials):
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)

    with pytest.raises(ValueError):
        api_credentials.set_credentials(1, platform, credentials)

    assert not config_file.exists()


@pytest.mark.parametrize(
    ("platform", "credentials"),
    [
        ("youtube", {"api_key": "valid-\x00-key"}),
        ("twitch", {"client_id": "valid-client-id", "client_secret": "valid-\x00-secret"}),
    ],
)
def test_read_credentials_rejects_null_bytes_without_overwriting(
    tmp_path, monkeypatch, platform, credentials
):
    config_file = tmp_path / "api_credentials.json"
    original = {"1": {platform: credentials}}
    config_file.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)

    with pytest.raises(JsonStoreError, match="Invalid credential values"):
        api_credentials.get(1, platform)

    assert json.loads(config_file.read_text(encoding="utf-8")) == original
