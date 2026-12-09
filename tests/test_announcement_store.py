import json

import announcement_store as store


def test_guild_isolation(monkeypatch, tmp_path):
    config_file = tmp_path / "annonce_config.json"
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)
    data = {"announcements": [
        {"id": 1, "guild_id": 10, "channel_id": 100},
        {"id": 2, "guild_id": 20, "channel_id": 200},
    ]}
    assert store.save(data)
    loaded = store.load()
    assert [a["id"] for a in store.for_guild(loaded, 10)] == [1]
    assert store.find(loaded, 20, 2)["channel_id"] == 200
    assert store.find(loaded, 10, 2) is None


def test_atomic_save_produces_valid_json(monkeypatch, tmp_path):
    config_file = tmp_path / "annonce_config.json"
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)
    assert store.save({"announcements": [{"id": 1, "guild_id": 42}]})
    assert json.loads(config_file.read_text(encoding="utf-8"))["announcements"][0]["guild_id"] == 42



def test_malformed_record_is_rejected_without_overwriting_existing_data(monkeypatch, tmp_path):
    config_file = tmp_path / "annonce_config.json"
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)
    original = {"announcements": [{"id": 1, "guild_id": 10}]}
    config_file.write_text(json.dumps(original), encoding="utf-8")

    assert not store.save({"announcements": [{"id": 2}]})
    assert json.loads(config_file.read_text(encoding="utf-8")) == original


def test_duplicate_announcement_ids_are_rejected(monkeypatch, tmp_path):
    config_file = tmp_path / "annonce_config.json"
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)
    duplicate = {
        "announcements": [
            {"id": 1, "guild_id": 10},
            {"id": 1, "guild_id": 10},
        ]
    }

    assert not store.save(duplicate)


def test_malformed_existing_store_fails_closed(monkeypatch, tmp_path):
    import pytest
    from safe_json import JsonStoreError

    config_file = tmp_path / "annonce_config.json"
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)
    original = {"announcements": [{"id": 1, "guild_id": 10}, {"id": 2}]}
    config_file.write_text(json.dumps(original), encoding="utf-8")

    with pytest.raises(JsonStoreError):
        store.load()

    assert json.loads(config_file.read_text(encoding="utf-8")) == original



def test_announcement_store_rejects_symlink_on_read(tmp_path, monkeypatch):
    import pytest
    from safe_json import JsonStoreError

    target = tmp_path / "outside.json"
    target.write_text('{"announcements": []}', encoding="utf-8")
    config_file = tmp_path / "annonce_config.json"
    try:
        config_file.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this platform")
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)

    with pytest.raises(JsonStoreError, match="symbolic link"):
        store.load()


def test_announcement_store_rejects_symlink_on_write(tmp_path, monkeypatch):
    import pytest
    from safe_json import JsonStoreError

    target = tmp_path / "outside.json"
    target.write_text('{"announcements": []}', encoding="utf-8")
    config_file = tmp_path / "annonce_config.json"
    try:
        config_file.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this platform")
    monkeypatch.setattr(store, "CONFIG_FILE", config_file)

    assert not store.save({"announcements": []})
    assert target.read_text(encoding="utf-8") == '{"announcements": []}'
