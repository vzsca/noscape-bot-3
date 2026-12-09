import json

import pytest

from safe_json import JsonStoreError, atomic_write, load_object


def test_load_missing_file_returns_default(tmp_path):
    path = tmp_path / "store.json"
    assert load_object(path, {"ok": True}) == {"ok": True}


def test_load_corrupt_file_raises(tmp_path):
    path = tmp_path / "store.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(JsonStoreError):
        load_object(path, {})


def test_atomic_write_round_trip(tmp_path):
    path = tmp_path / "store.json"
    atomic_write(path, {"value": 42})
    assert json.loads(path.read_text(encoding="utf-8")) == {"value": 42}
    assert not path.with_name(".store.json.tmp").exists()



def test_load_rejects_symbolic_link(tmp_path):
    target = tmp_path / "target.json"
    target.write_text('{"secret": "value"}', encoding="utf-8")
    link = tmp_path / "store.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this platform")

    with pytest.raises(JsonStoreError, match="symbolic link|Unable to load"):
        load_object(link, {})

    assert json.loads(target.read_text(encoding="utf-8")) == {"secret": "value"}


def test_load_rejects_non_regular_file(tmp_path):
    directory = tmp_path / "store.json"
    directory.mkdir()

    with pytest.raises(JsonStoreError, match="non-regular"):
        load_object(directory, {})



def test_failed_atomic_write_preserves_previous_file_and_cleans_temp(tmp_path):
    path = tmp_path / "store.json"
    original = '{"stable": true}\n'
    path.write_text(original, encoding="utf-8")

    with pytest.raises(JsonStoreError):
        atomic_write(path, {"not_serializable": object()})

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob(".store.json.*.tmp")) == []
