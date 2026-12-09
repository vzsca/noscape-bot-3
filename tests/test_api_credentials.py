import api_credentials


def test_guild_credentials_are_isolated(tmp_path, monkeypatch):
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    api_credentials.set_credentials(1, "youtube", {"api_key": "server-one-key"})
    assert api_credentials.get(1, "youtube")["api_key"] == "server-one-key"
    assert api_credentials.get(2, "youtube") is None


def test_remove_credentials(tmp_path, monkeypatch):
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    api_credentials.set_credentials(1, "twitch", {"client_id": "client-id", "client_secret": "client-secret"})
    assert api_credentials.remove(1, "twitch")
    assert api_credentials.get(1, "twitch") is None



def test_credentials_file_is_private_on_posix(tmp_path, monkeypatch):
    import os
    import stat

    if os.name == "nt":
        return
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    api_credentials.set_credentials(1, "youtube", {"api_key": "test-key"})
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600


def test_existing_credentials_file_permissions_are_restricted(tmp_path, monkeypatch):
    import os
    import stat

    if os.name == "nt":
        return
    config_file = tmp_path / "api_credentials.json"
    config_file.write_text('{"1": {"youtube": {"api_key": "test-key"}}}', encoding="utf-8")
    config_file.chmod(0o644)
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    assert api_credentials.get(1, "youtube")["api_key"] == "test-key"
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600



def test_credentials_store_rejects_symlink_on_read(tmp_path, monkeypatch):
    import pytest

    from safe_json import JsonStoreError

    target = tmp_path / "outside.json"
    target.write_text('{"1": {"youtube": {"api_key": "secret"}}}', encoding="utf-8")
    config_file = tmp_path / "api_credentials.json"
    try:
        config_file.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this platform")
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)

    with pytest.raises(JsonStoreError, match="symbolic link"):
        api_credentials.get(1, "youtube")


def test_credentials_store_rejects_symlink_on_write(tmp_path, monkeypatch):
    import pytest

    from safe_json import JsonStoreError

    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    config_file = tmp_path / "api_credentials.json"
    try:
        config_file.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this platform")
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)

    with pytest.raises(JsonStoreError, match="symbolic link"):
        api_credentials.set_credentials(1, "youtube", {"api_key": "secret"})
    assert target.read_text(encoding="utf-8") == "{}"

def test_reads_are_cached_until_the_file_changes(tmp_path, monkeypatch):
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)
    api_credentials.set_credentials(1, "youtube", {"api_key": "first-key-1"})
    reads = []
    original = api_credentials._read_file
    monkeypatch.setattr(api_credentials, "_read_file", lambda: reads.append(1) or original())
    for _ in range(5):
        assert api_credentials.get(1, "youtube")["api_key"] == "first-key-1"
    assert len(reads) == 1
    config_file.write_text('{"1": {"youtube": {"api_key": "second-key-2"}}}', encoding="utf-8")
    assert api_credentials.get(1, "youtube")["api_key"] == "second-key-2"


def test_returned_credentials_cannot_corrupt_the_cache(tmp_path, monkeypatch):
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)
    api_credentials.set_credentials(1, "youtube", {"api_key": "original-key"})
    api_credentials.get(1, "youtube")["api_key"] = "tampered"
    assert api_credentials.get(1, "youtube")["api_key"] == "original-key"


def test_set_and_remove_invalidate_the_cache(tmp_path, monkeypatch):
    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)
    api_credentials.set_credentials(1, "youtube", {"api_key": "key-number-1"})
    assert api_credentials.get(1, "youtube")
    api_credentials.set_credentials(1, "youtube", {"api_key": "key-number-2"})
    assert api_credentials.get(1, "youtube")["api_key"] == "key-number-2"
    assert api_credentials.remove(1, "youtube")
    assert api_credentials.get(1, "youtube") is None



def test_malformed_credential_records_fail_closed_without_overwrite(tmp_path, monkeypatch):
    import json
    import pytest

    from safe_json import JsonStoreError

    config_file = tmp_path / "api_credentials.json"
    original = {"1": {"youtube": {"api_key": "existing-secret"}}, "broken": {"twitch": {}}}
    config_file.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)

    with pytest.raises(JsonStoreError):
        api_credentials.get(1, "youtube")
    with pytest.raises(JsonStoreError):
        api_credentials.set_credentials(2, "youtube", {"api_key": "new-secret"})

    assert json.loads(config_file.read_text(encoding="utf-8")) == original


def test_unknown_platform_record_is_not_silently_discarded(tmp_path, monkeypatch):
    import json
    import pytest

    from safe_json import JsonStoreError

    config_file = tmp_path / "api_credentials.json"
    original = {"1": {"legacy-platform": {"token": "legacy-secret"}}}
    config_file.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)

    with pytest.raises(JsonStoreError):
        api_credentials.get(1, "youtube")
    assert json.loads(config_file.read_text(encoding="utf-8")) == original

def test_cached_credentials_do_not_bypass_symlink_protection(tmp_path, monkeypatch):
    import os

    import pytest

    from safe_json import JsonStoreError

    if os.name == "nt":
        pytest.skip("Symlink creation requires elevated privileges on Windows.")

    config_file = tmp_path / "api_credentials.json"
    target_file = tmp_path / "credentials-target.json"
    config_file.write_text(
        '{"1": {"youtube": {"api_key": "existing-secret"}}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)

    assert api_credentials.get(1, "youtube")["api_key"] == "existing-secret"
    config_file.rename(target_file)
    config_file.symlink_to(target_file)

    with pytest.raises(JsonStoreError, match="symbolic link"):
        api_credentials.get(1, "youtube")



def test_empty_or_unexpected_credential_fields_fail_closed(tmp_path, monkeypatch):
    import json
    import pytest

    from safe_json import JsonStoreError

    config_file = tmp_path / "api_credentials.json"
    cases = [
        {"1": {"youtube": {}}},
        {"1": {"youtube": {"api_key": "valid-key", "extra": "unexpected"}}},
        {"1": {"twitch": {"client_id": "valid-client-id"}}},
        {"1": {"twitch": {"client_id": "valid-client-id", "client_secret": " "}}},
    ]
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    for malformed in cases:
        config_file.write_text(json.dumps(malformed), encoding="utf-8")
        monkeypatch.setattr(api_credentials, "_CACHE", None)
        with pytest.raises(JsonStoreError):
            api_credentials.get(1, "youtube")
        assert json.loads(config_file.read_text(encoding="utf-8")) == malformed



def test_set_credentials_rejects_unexpected_fields_without_writing(tmp_path, monkeypatch):
    import pytest

    config_file = tmp_path / "api_credentials.json"
    monkeypatch.setattr(api_credentials, "CONFIG_FILE", config_file)
    monkeypatch.setattr(api_credentials, "_CACHE", None)

    with pytest.raises(ValueError):
        api_credentials.set_credentials(1, "youtube", {"api_key": "valid-key", "extra": "value"})
    with pytest.raises(ValueError):
        api_credentials.set_credentials(1, "twitch", {"client_id": "valid-id"})
    with pytest.raises(ValueError):
        api_credentials.set_credentials(1, "youtube", {"api_key": " "})

    assert not config_file.exists()
