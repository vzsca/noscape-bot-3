"""Operational backup scripts must preserve the encrypted, isolated restore flow."""

import io
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_backup_script_encrypts_directly_and_restarts_running_bot():
    script = (ROOT / "scripts" / "backup-data.sh").read_text(encoding="utf-8")

    assert 'age --recipient "$AGE_RECIPIENT"' in script
    assert '--volume "$volume:/data:ro"' in script
    assert '--cap-drop ALL --user 10001:10001' in script
    assert 'docker compose stop bot' in script
    assert 'docker compose start bot' in script
    assert 'trap cleanup EXIT' in script
    assert 'Refusing to overwrite existing backup' in script
    assert 'temp_output=' in script


def _run_restore_archive(tmp_path: Path, members, *, max_file_bytes=None, max_total_bytes=None):
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    match = re.search(r"""restore_archive='(.*?)'\necho "Validating""", script, re.DOTALL)
    assert match, "restore archive program not found"
    source = match.group(1)
    target = Path(tempfile.mkdtemp(prefix="restore-", dir=tmp_path))
    source = source.replace('root = "/restore"', f"root = {str(target)!r}")
    # Exercise archive validation without requiring root privileges in CI.
    source = source.replace(
        "os.chown(current, 10001, 10001)",
        "os.chown(current, os.getuid(), os.getgid())",
    ).replace(
        "os.chown(path, 10001, 10001)",
        "os.chown(path, os.getuid(), os.getgid())",
    )
    if max_file_bytes is not None:
        source = source.replace(
            "max_file_bytes = 256 * 1024 * 1024",
            f"max_file_bytes = {max_file_bytes}",
        )
    if max_total_bytes is not None:
        source = source.replace(
            "max_total_bytes = 1024 * 1024 * 1024",
            f"max_total_bytes = {max_total_bytes}",
        )
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        for info, payload in members:
            archive.addfile(info, io.BytesIO(payload) if payload is not None else None)
    return subprocess.run(
        [sys.executable, "-c", source],
        input=archive_buffer.getvalue(),
        capture_output=True,
        check=False,
    ), target


def test_restore_archive_extracts_regular_files_safely(tmp_path):
    payload = b'{"channel_id": "123"}'
    info = tarfile.TarInfo("settings.json")
    info.size = len(payload)
    result, target = _run_restore_archive(tmp_path, [(info, payload)])

    assert result.returncode == 0, result.stderr.decode()
    assert (target / "settings.json").read_bytes() == payload


def test_restore_archive_rejects_symlinks(tmp_path):
    link = tarfile.TarInfo("settings-link")
    link.type = tarfile.SYMTYPE
    link.linkname = "settings.json"
    result, _ = _run_restore_archive(tmp_path, [(link, None)])

    assert result.returncode != 0
    assert b"link or special file" in result.stderr


def test_restore_archive_sanitizes_absolute_paths_inside_restore_root(tmp_path):
    payload = b"safe"
    info = tarfile.TarInfo("/outside.json")
    info.size = len(payload)
    result, target = _run_restore_archive(tmp_path, [(info, payload)])

    assert result.returncode == 0, result.stderr.decode()
    assert (target / "outside.json").read_bytes() == payload
    assert not (tmp_path / "outside.json").exists()


def test_restore_archive_rejects_parent_traversal_paths(tmp_path):
    for name in ("../outside.json", "nested/../../outside.json"):
        payload = b"blocked"
        info = tarfile.TarInfo(name)
        info.size = len(payload)
        result, target = _run_restore_archive(tmp_path, [(info, payload)])

        assert result.returncode != 0, name
        assert not list(target.rglob("*")), name
        assert not (tmp_path / "outside.json").exists()


def test_restore_archive_rejects_hardlinks_and_special_files(tmp_path):
    hardlink = tarfile.TarInfo("linked.json")
    hardlink.type = tarfile.LNKTYPE
    hardlink.linkname = "settings.json"
    result, _ = _run_restore_archive(tmp_path, [(hardlink, None)])
    assert result.returncode != 0
    assert b"link or special file" in result.stderr

    fifo = tarfile.TarInfo("named-pipe")
    fifo.type = tarfile.FIFOTYPE
    result, _ = _run_restore_archive(tmp_path, [(fifo, None)])
    assert result.returncode != 0
    assert b"link or special file" in result.stderr


def test_restore_archive_rejects_empty_archives(tmp_path):
    result, target = _run_restore_archive(tmp_path, [])

    assert result.returncode != 0
    assert b"archive is empty" in result.stderr
    assert list(target.iterdir()) == []


def test_restore_archive_enforces_archive_entry_count_limit(tmp_path):
    members = []
    for index in range(3):
        payload = str(index).encode()
        info = tarfile.TarInfo(f"file-{index}.json")
        info.size = len(payload)
        members.append((info, payload))

    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    match = re.search(r"""restore_archive='(.*?)'\necho "Validating""", script, re.DOTALL)
    assert match, "restore archive program not found"
    source = match.group(1).replace("max_members = 10000", "max_members = 2")
    target = tmp_path / "entry-limit"
    target.mkdir()
    source = source.replace('root = "/restore"', f"root = {str(target)!r}")
    source = source.replace(
        "os.chown(current, 10001, 10001)",
        "os.chown(current, os.getuid(), os.getgid())",
    ).replace(
        "os.chown(path, 10001, 10001)",
        "os.chown(path, os.getuid(), os.getgid())",
    )
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        for info, payload in members:
            archive.addfile(info, io.BytesIO(payload))
    result = subprocess.run(
        [sys.executable, "-c", source],
        input=archive_buffer.getvalue(),
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert b"too many archive entries" in result.stderr


def test_restore_archive_rejects_duplicate_normalized_paths(tmp_path):
    first = tarfile.TarInfo("settings.json")
    first_payload = b"first"
    first.size = len(first_payload)
    second = tarfile.TarInfo("./settings.json")
    second_payload = b"second"
    second.size = len(second_payload)
    result, _ = _run_restore_archive(
        tmp_path, [(first, first_payload), (second, second_payload)]
    )

    assert result.returncode != 0
    assert b"duplicate archive paths" in result.stderr


def test_restore_archive_rejects_paths_colliding_after_absolute_path_filtering(tmp_path):
    relative = tarfile.TarInfo("settings.json")
    relative_payload = b"first"
    relative.size = len(relative_payload)
    absolute = tarfile.TarInfo("/settings.json")
    absolute_payload = b"second"
    absolute.size = len(absolute_payload)
    result, _ = _run_restore_archive(
        tmp_path, [(relative, relative_payload), (absolute, absolute_payload)]
    )

    assert result.returncode != 0
    assert b"duplicate archive paths" in result.stderr


def test_restore_archive_enforces_per_file_and_total_size_limits(tmp_path):
    payload = b"x" * 17
    info = tarfile.TarInfo("large.json")
    info.size = len(payload)
    result, _ = _run_restore_archive(
        tmp_path, [(info, payload)], max_file_bytes=16
    )

    assert result.returncode != 0
    assert b"restore size limit" in result.stderr

    first = tarfile.TarInfo("one.json")
    first.size = 20
    second = tarfile.TarInfo("two.json")
    second.size = 20
    result, _ = _run_restore_archive(
        tmp_path,
        [(first, b"a" * 20), (second, b"b" * 20)],
        max_total_bytes=32,
    )

    assert result.returncode != 0
    assert b"total restore size limit" in result.stderr


def test_restore_script_validates_once_in_staging_before_publishing():
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")

    assert 'AGE_IDENTITY_FILE' in script
    assert '|| -L "$AGE_IDENTITY_FILE" ]]; then' in script
    assert '[[ ! -f "$backup" || -L "$backup" ]]' in script
    assert 'docker volume inspect "$volume"' in script
    assert 'not os.listdir("/restore")' in script
    assert 'tarfile.data_filter(member, root)' in script
    assert 'max_members = 10000' in script
    assert 'max_file_bytes = 256 * 1024 * 1024' in script
    assert 'max_total_bytes = 1024 * 1024 * 1024' in script
    assert 'duplicate archive paths' in script
    assert 'member.isdir() or member.isreg()' in script
    assert 'os.chown(path, 10001, 10001)' in script
    # Restore runs with all capabilities dropped except CHOWN, which is
    # required for the explicit UID/GID normalization performed in Python.
    assert script.count('--cap-drop ALL --cap-add CHOWN \\\n    --security-opt no-new-privileges --volume "$staging_volume:/restore"') == 1
    assert '--cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE' in script
    assert 'Refusing to restore into a volume attached to a container.' in script
    assert 'docker ps --all --quiet --filter "volume=$volume"' in script
    assert 'docker volume create --label "com.noscape.restore.owner=$staging_id" "$staging_volume"' in script
    assert 'staging_owner' in script
    assert 'trap cleanup EXIT' in script
    assert 'if [[ "$owner" == "$staging_id" ]]' in script
    assert '--volume "$staging_volume:/restore"' in script
    assert '--volume "$staging_volume:/staging:ro"' in script
    assert 'shutil.copytree(source, temporary, dirs_exist_ok=True, copy_function=shutil.copy2)' in script
    assert script.count('age --decrypt --identity "$AGE_IDENTITY_FILE" "$backup"') == 1



def _install_fake_backup_tools(tmp_path: Path, *, fail_age: bool = False) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "compose" && "$2" == "ps" ]]; then
  echo fake-container
elif [[ "$1" == "compose" && "$2" == "start" && "${FAIL_COMPOSE_START:-false}" == "true" ]]; then
  exit 17
elif [[ "$1" == "compose" && ( "$2" == "stop" || "$2" == "start" ) ]]; then
  exit 0
elif [[ "$1" == "inspect" ]]; then
  if [[ "$3" == *State.Running* ]]; then echo "${BOT_RUNNING:-true}"; else echo fake-volume; fi
elif [[ "$1" == "run" ]]; then
  if [[ "${FAIL_DOCKER_RUN:-false}" == "true" ]]; then
    printf 'partial-archive-data'
    exit 42
  fi
  printf 'encrypted-source-data'
else
  exit 2
fi
""",
        encoding="utf-8",
    )
    age = bin_dir / "age"
    age.write_text(
        """#!/usr/bin/env bash
set -eu
output=""
while (($#)); do
  if [[ "$1" == "--output" ]]; then output="$2"; shift 2; else shift; fi
done
[[ -n "$output" ]]
[[ ! -e "$output" ]] || exit 23
"""
        + ("cat >/dev/null; exit 9\n" if fail_age else 'cat > "$output"\n'),
        encoding="utf-8",
    )
    docker.chmod(0o755)
    age.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALL_LOG": str(tmp_path / "calls.log"),
        "AGE_RECIPIENT": "age1testrecipient",
    }


def test_backup_creates_age_output_at_a_nonexistent_path_and_restarts_bot(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path)

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert output.read_bytes() == b"encrypted-source-data"
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose stop bot" in calls
    assert "compose start bot" in calls
    assert not list(tmp_path.glob("backup.tar.gz.age.tmp.*"))


def test_backup_restarts_bot_and_removes_temp_data_when_encryption_fails(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path, fail_age=True)

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert not output.exists()
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose stop bot" in calls
    assert "compose start bot" in calls
    assert not list(tmp_path.glob("backup.tar.gz.age.tmp.*"))



def test_backup_fails_if_docker_archive_stream_fails_even_when_age_sees_eof(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path)
    env["FAIL_DOCKER_RUN"] = "true"

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert not output.exists()
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose stop bot" in calls
    assert "compose start bot" in calls
    assert not list(tmp_path.glob("backup.tar.gz.age.tmp.*"))


def test_backup_attempts_restart_even_when_temporary_cleanup_fails(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path)
    real_rm = subprocess.run(["bash", "-lc", "command -v rm"], capture_output=True, text=True, check=True).stdout.strip()
    rm = tmp_path / "bin" / "rm"
    rm.write_text(
        f"""#!/usr/bin/env bash
for arg in "$@"; do
  if [[ "$arg" == *".tmp."* && "${{FAIL_TEMP_CLEANUP:-false}}" == "true" ]]; then
    echo "simulated temporary cleanup failure" >&2
    exit 19
  fi
done
exec "{real_rm}" "$@"
""",
        encoding="utf-8",
    )
    rm.chmod(0o755)
    env["FAIL_TEMP_CLEANUP"] = "true"

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert output.read_bytes() == b"encrypted-source-data"
    assert "could not remove backup temporary directory" in result.stderr
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose start bot" in calls
    # The injected rm failure intentionally leaves the temporary directory;
    # remove it with Python so the test itself does not leak files.
    for leftover in tmp_path.glob("backup.tar.gz.age.tmp.*"):
        import shutil
        shutil.rmtree(leftover)


def test_backup_reports_restart_failure_after_cleaning_temporary_data(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path)
    env["FAIL_COMPOSE_START"] = "true"

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    # The encrypted backup is valid and published, but the operation must
    # report failure because the previously running service stayed stopped.
    assert result.returncode != 0
    assert output.read_bytes() == b"encrypted-source-data"
    assert "could not be restarted" in result.stderr
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose start bot" in calls
    assert not list(tmp_path.glob("backup.tar.gz.age.tmp.*"))


def test_backup_does_not_start_bot_that_was_already_stopped(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path)
    env["BOT_RUNNING"] = "false"

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose stop bot" not in calls
    assert "compose start bot" not in calls


def test_backup_refuses_existing_output_without_stopping_bot(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    output.write_bytes(b"keep existing backup")
    env = _install_fake_backup_tools(tmp_path)

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert output.read_bytes() == b"keep existing backup"
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose stop bot" not in calls

 

def test_backup_never_overwrites_destination_created_during_encryption(tmp_path):
    output = tmp_path / "backup.tar.gz.age"
    env = _install_fake_backup_tools(tmp_path)
    age = tmp_path / "bin" / "age"
    age_script = age.read_text(encoding="utf-8")
    age.write_text(
        age_script.replace(
            'cat > "$output"',
            'printf "racing-file" > "$RACE_OUTPUT"\ncat > "$output"',
        ),
        encoding="utf-8",
    )
    env["RACE_OUTPUT"] = str(output)

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup-data.sh"), str(output)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert output.read_bytes() == b"racing-file"
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "compose stop bot" in calls
    assert "compose start bot" in calls
    assert not list(tmp_path.glob("backup.tar.gz.age.tmp.*"))


def test_restore_validation_failure_never_publishes_to_target_and_cleans_staging(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "restore-calls.log"
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "compose" ]]; then
  exit 0
elif [[ "$1" == "ps" ]]; then
  exit 0
elif [[ "$1" == "volume" && "$2" == "inspect" ]]; then
  [[ "$3" == "target-volume" ]] && exit 0
  if [[ "$3" == "--format" ]]; then cat "$OWNER_FILE"; exit 0; fi
  exit 1
elif [[ "$1" == "volume" && "$2" == "create" ]]; then
  printf '%s' "$4" | sed 's/.*=//' > "$OWNER_FILE"
  exit 0
elif [[ "$1" == "volume" && "$2" == "rm" ]]; then
  exit 0
elif [[ "$1" == "run" ]]; then
  args="$*"
  if [[ "$args" == *"target-volume:/restore"* ]]; then
    exit 0
  elif [[ "$args" == *"noscape-restore-"* ]]; then
    cat >/dev/null
    exit 42
  fi
fi
exit 3
""",
        encoding="utf-8",
    )
    age = bin_dir / "age"
    age.write_text(
        """#!/usr/bin/env bash
set -eu
printf 'ciphertext'
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    age.chmod(0o755)
    identity = tmp_path / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-TEST", encoding="utf-8")
    backup = tmp_path / "backup.tar.gz.age"
    backup.write_bytes(b"encrypted")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
        "OWNER_FILE": str(tmp_path / "staging-owner"),
        "AGE_IDENTITY_FILE": str(identity),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "restore-data.sh"), str(backup), "target-volume"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    calls = call_log.read_text(encoding="utf-8")
    assert "volume rm noscape-restore-" in calls
    run_calls = [line for line in calls.splitlines() if line.startswith("run --rm")]
    assert len(run_calls) == 2  # target emptiness check + staged extraction; no publish step
    assert "target-volume:/restore:ro" in run_calls[0]
    assert "noscape-restore-" in run_calls[1]


def test_restore_refuses_target_volume_attached_to_any_container(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "restore-calls.log"
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "volume" && "$2" == "inspect" ]]; then
  exit 0
elif [[ "$1" == "ps" ]]; then
  echo attached-container-id
  exit 0
fi
exit 3
""",
        encoding="utf-8",
    )
    age = bin_dir / "age"
    age.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    age.chmod(0o755)
    identity = tmp_path / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-TEST", encoding="utf-8")
    backup = tmp_path / "backup.tar.gz.age"
    backup.write_bytes(b"encrypted")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
        "OWNER_FILE": str(tmp_path / "staging-owner"),
        "AGE_IDENTITY_FILE": str(identity),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "restore-data.sh"), str(backup), "target-volume"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "attached to a container" in result.stderr
    calls = call_log.read_text(encoding="utf-8")
    assert "ps --all --quiet --filter volume=target-volume" in calls
    assert "volume create" not in calls
    assert " run " not in f" {calls} "


def test_restore_publishes_only_after_staged_extraction_succeeds(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "restore-calls.log"
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "compose" ]]; then
  exit 0
elif [[ "$1" == "ps" ]]; then
  exit 0
elif [[ "$1" == "volume" && "$2" == "inspect" ]]; then
  [[ "$3" == "target-volume" ]] && exit 0
  if [[ "$3" == "--format" ]]; then cat "$OWNER_FILE"; exit 0; fi
  exit 1
elif [[ "$1" == "volume" && "$2" == "create" ]]; then
  printf '%s' "$4" | sed 's/.*=//' > "$OWNER_FILE"
  exit 0
elif [[ "$1" == "volume" && "$2" == "rm" ]]; then
  exit 0
elif [[ "$1" == "run" ]]; then
  args="$*"
  if [[ "$args" == *"target-volume:/restore"* && "$args" != *"noscape-restore-"* ]]; then
    exit 0
  elif [[ "$args" == *"noscape-restore-"* ]]; then
    cat >/dev/null
    exit 0
  fi
fi
exit 3
""",
        encoding="utf-8",
    )
    age = bin_dir / "age"
    age.write_text(
        """#!/usr/bin/env bash
set -eu
printf 'ciphertext'
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    age.chmod(0o755)
    identity = tmp_path / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-TEST", encoding="utf-8")
    backup = tmp_path / "backup.tar.gz.age"
    backup.write_bytes(b"encrypted")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
        "OWNER_FILE": str(tmp_path / "staging-owner"),
        "AGE_IDENTITY_FILE": str(identity),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "restore-data.sh"), str(backup), "target-volume"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    restore_script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    calls = call_log.read_text(encoding="utf-8")
    run_calls = [line for line in calls.splitlines() if line.startswith("run --rm")]
    assert len(run_calls) == 3  # preflight, staged extraction, publication with in-container emptiness check
    assert "target-volume:/restore:ro" in run_calls[0]
    assert "noscape-restore-" in run_calls[1]
    assert "noscape-restore-" in run_calls[2]
    assert "target-volume:/restore" in run_calls[2]
    assert "if os.listdir(target):" in restore_script
    assert "temporary = tempfile.mkdtemp(prefix=\".noscape-restore-\", dir=target)" in restore_script
    assert "for name in reversed(published):" in restore_script
    assert "shutil.rmtree(temporary, ignore_errors=False)" in restore_script
    assert "volume rm noscape-restore-" in calls



def test_restore_staging_volume_collision_never_deletes_unowned_volume(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "restore-calls.log"
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "volume" && "$2" == "inspect" ]]; then
  if [[ "$3" == "target-volume" ]]; then exit 0; fi
  if [[ "$3" == "--format" ]]; then echo another-run-owner; exit 0; fi
elif [[ "$1" == "ps" ]]; then
  exit 0
elif [[ "$1" == "run" ]]; then
  exit 0
elif [[ "$1" == "volume" && "$2" == "create" ]]; then
  # Simulate Docker returning an already-existing volume name.
  exit 0
fi
exit 3
""",
        encoding="utf-8",
    )
    age = bin_dir / "age"
    age.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    age.chmod(0o755)
    identity = tmp_path / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-TEST", encoding="utf-8")
    backup = tmp_path / "backup.tar.gz.age"
    backup.write_bytes(b"encrypted")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
        "AGE_IDENTITY_FILE": str(identity),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "restore-data.sh"), str(backup), "target-volume"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "Staging volume name collision" in result.stderr
    calls = call_log.read_text(encoding="utf-8")
    assert "volume create --label" in calls
    assert "volume rm" not in calls
    assert " run " not in f" {calls} "


def test_restore_reports_plaintext_staging_volume_cleanup_failure(tmp_path):
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    match = re.search(r"""cleanup\(\) \{.*?\n\}\ntrap cleanup EXIT""", script, re.DOTALL)
    assert match, "restore cleanup trap not found"
    cleanup = match.group(0).replace("\ntrap cleanup EXIT", "")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
if [[ "$1" == "volume" && "$2" == "inspect" ]]; then
  echo "$STAGING_ID"
  exit 0
elif [[ "$1" == "volume" && "$2" == "rm" ]]; then
  exit 23
else
  exit 2
fi
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STAGING_ID": "run-owner",
    }

    result = subprocess.run(
        [
            "bash",
            "-c",
            'staging_id="run-owner"; staging_volume="noscape-restore-test"; '
            + cleanup
            + '; cleanup; exit 0',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "could not remove this run's plaintext restore staging volume" in result.stderr


def test_restore_cleanup_preserves_original_failure_status(tmp_path):
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    match = re.search(r"""cleanup\(\) \{.*?\n\}\ntrap cleanup EXIT""", script, re.DOTALL)
    assert match, "restore cleanup trap not found"
    cleanup = match.group(0).replace("\ntrap cleanup EXIT", "")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
if [[ "$1" == "volume" && "$2" == "inspect" ]]; then
  echo "$STAGING_ID"
  exit 0
elif [[ "$1" == "volume" && "$2" == "rm" ]]; then
  exit 23
fi
exit 2
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STAGING_ID": "run-owner",
    }

    result = subprocess.run(
        [
            "bash",
            "-c",
            'staging_id="run-owner"; staging_volume="noscape-restore-test"; '
            + cleanup
            + '; trap cleanup EXIT; exit 7',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 7
    assert "could not remove this run's plaintext restore staging volume" in result.stderr


def test_restore_reports_unverifiable_staging_volume_cleanup(tmp_path):
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    match = re.search(r"""cleanup\(\) \{.*?\n\}\ntrap cleanup EXIT""", script, re.DOTALL)
    assert match, "restore cleanup trap not found"
    cleanup = match.group(0).replace("\ntrap cleanup EXIT", "")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/usr/bin/env bash\nexit 23\n", encoding="utf-8")
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    result = subprocess.run(
        [
            "bash",
            "-c",
            'staging_id="run-owner"; staging_volume="noscape-restore-test"; '
            + cleanup
            + '; cleanup; exit 0',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "could not verify cleanup of the plaintext restore staging volume" in result.stderr


def _run_restore_publisher(
    tmp_path: Path,
    *,
    fail_after_first_move: bool = False,
    fail_during_copy: bool = False,
    fail_rollback: bool = False,
):
    script = (ROOT / "scripts" / "restore-data.sh").read_text(encoding="utf-8")
    match = re.search(r"""copy_archive='(.*?)'\necho "Publishing""", script, re.DOTALL)
    assert match, "restore publisher program not found"
    source = match.group(1)
    staging = tmp_path / "staging"
    target = tmp_path / "target"
    staging.mkdir()
    target.mkdir()
    (staging / "settings.json").write_text('{"ok": true}', encoding="utf-8")
    nested = staging / "nested"
    nested.mkdir()
    (nested / "state.json").write_text('{"state": 1}', encoding="utf-8")
    source = source.replace('source = "/staging"', f"source = {str(staging)!r}")
    source = source.replace('target = "/restore"', f"target = {str(target)!r}")
    source = source.replace("os.chown(current, 10001, 10001)", "os.chown(current, os.getuid(), os.getgid())")
    source = source.replace("os.chown(path, 10001, 10001)", "os.chown(path, os.getuid(), os.getgid())")
    if fail_during_copy:
        source = source.replace(
            "import os, shutil, tempfile",
            """import os, shutil, tempfile
_real_copy2 = shutil.copy2
_copy_count = 0
def _fail_second_copy(src, dst, *args, **kwargs):
    global _copy_count
    _copy_count += 1
    if _copy_count == 2:
        raise OSError("simulated staging copy interruption")
    return _real_copy2(src, dst, *args, **kwargs)
shutil.copy2 = _fail_second_copy""",
        )
    if fail_after_first_move:
        source = source.replace(
            "import os, shutil, tempfile",
            """import os, shutil, tempfile
_real_replace = os.replace
_replace_count = 0
def _fail_second_replace(src, dst):
    global _replace_count
    _replace_count += 1
    if _replace_count == 2:
        raise OSError("simulated publication interruption")
    return _real_replace(src, dst)
os.replace = _fail_second_replace""",
        )
    if fail_rollback:
        source = source.replace(
            "os.replace = _fail_second_replace",
            """os.replace = _fail_second_replace
_real_rmtree = shutil.rmtree
_real_unlink = os.unlink
def _is_published_target(path):
    return os.path.dirname(path) == target and not os.path.basename(path).startswith(".noscape-restore-")
def _fail_rollback_rmtree(path, *args, **kwargs):
    if _is_published_target(path):
        raise OSError("simulated rollback cleanup failure")
    return _real_rmtree(path, *args, **kwargs)
def _fail_rollback_unlink(path, *args, **kwargs):
    if _is_published_target(path):
        raise OSError("simulated rollback cleanup failure")
    return _real_unlink(path, *args, **kwargs)
shutil.rmtree = _fail_rollback_rmtree
os.unlink = _fail_rollback_unlink""",
        )
    result = subprocess.run(
        [sys.executable, "-c", source],
        capture_output=True,
        text=True,
        check=False,
    )
    return result, target


def test_restore_publisher_copies_complete_tree_and_removes_temporary_directory(tmp_path):
    result, target = _run_restore_publisher(tmp_path)

    assert result.returncode == 0, result.stderr
    assert (target / "settings.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert (target / "nested" / "state.json").read_text(encoding="utf-8") == '{"state": 1}'
    assert sorted(path.name for path in target.iterdir()) == ["nested", "settings.json"]


def test_restore_publisher_rolls_back_entries_when_publication_is_interrupted(tmp_path):
    result, target = _run_restore_publisher(tmp_path, fail_after_first_move=True)

    assert result.returncode != 0
    assert "simulated publication interruption" in result.stderr
    assert list(target.iterdir()) == []



def test_restore_publisher_removes_partial_temporary_copy_on_copy_failure(tmp_path):
    result, target = _run_restore_publisher(tmp_path, fail_during_copy=True)

    assert result.returncode != 0
    assert "simulated staging copy interruption" in result.stderr
    assert list(target.iterdir()) == []


def test_restore_publisher_reports_rollback_failure_and_leaves_target_for_discard(tmp_path):
    result, target = _run_restore_publisher(
        tmp_path, fail_after_first_move=True, fail_rollback=True
    )

    assert result.returncode != 0
    assert "simulated publication interruption" in result.stderr
    assert "simulated rollback cleanup failure" in result.stderr
    assert len(list(target.iterdir())) == 1
    assert not list(target.glob(".noscape-restore-*"))
