"""Operational backup scripts must preserve the encrypted, isolated restore flow."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_backup_script_encrypts_directly_and_restarts_running_bot():
    script = (ROOT / "scripts" / "backup-data.sh").read_text(encoding="utf-8")

    assert 'age --recipient "$AGE_RECIPIENT"' in script
    assert '--volume "$volume:/data:ro"' in script
    assert 'docker compose stop bot' in script
    assert 'docker compose start bot' in script
    assert 'trap cleanup EXIT' in script
    assert 'Refusing to overwrite existing backup' in script
    assert 'temp_output=' in script


def test_restore_script_requires_new_empty_volume_and_safe_regular_files():
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")

    assert 'AGE_IDENTITY_FILE' in script
    assert 'docker volume inspect "$volume"' in script
    assert 'not os.listdir("/restore")' in script
    assert 'tarfile.data_filter' in script
    assert 'member.isdir() or member.isreg()' in script
    assert 'os.chown(path, 10001, 10001)' in script
    assert 'Refusing to restore into the volume currently mounted by the bot.' in script
