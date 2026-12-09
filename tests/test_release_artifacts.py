"""Release artifact consistency and container hardening checks."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_noscape_manifest_has_consistent_release_identity():
    manifest = json.loads((ROOT / "noscape-manifest.json").read_text(encoding="utf-8"))
    version = manifest["version"]

    parts = version.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() and (part == "0" or not part.startswith("0")) for part in parts)
    assert manifest["manifest_version"] == 1
    assert manifest["bot_id"] == "noscape-bot-3"
    assert manifest["release_repository"] == "vzsca/noscape-bot-3"
    assert manifest["image"] == f"ghcr.io/vzsca/noscape-bot-3:{version}"
    assert manifest["min_core_version"]


def test_manifest_declares_required_discord_secret_and_persistent_data():
    manifest = json.loads((ROOT / "noscape-manifest.json").read_text(encoding="utf-8"))
    environment = {item["name"]: item for item in manifest["environment"]}
    volumes = manifest["volumes"]

    assert environment["DISCORD_TOKEN"]["required"] is True
    assert environment["DISCORD_TOKEN"]["secret"] is True
    assert any(item["target"] == "/data" for item in volumes)


def test_compose_uses_the_manifest_image_and_secure_runtime_defaults():
    manifest = json.loads((ROOT / "noscape-manifest.json").read_text(encoding="utf-8"))
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")

    assert f"image: {manifest['image']}" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "cap_drop:" in compose and "      - ALL" in compose
    assert "DISCORD_TOKEN: ${DISCORD_TOKEN" in compose
    assert "NOSCAPE_DATA_DIR: /data" in compose
    assert "noscape_bot_3_data:/data" in compose


def test_docker_image_runs_non_root_and_persists_data():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "USER 10001:10001" in dockerfile
    assert 'VOLUME ["/data"]' in dockerfile
    assert 'CMD ["python", "main.py"]' in dockerfile


def test_runtime_dependencies_are_explicit_and_exclude_dev_tools():
    requirements = (ROOT / "requirements-runtime.txt").read_text(encoding="utf-8").lower()

    assert "discord.py==" in requirements
    assert "aiohttp==" in requirements
    assert "python-dotenv==" in requirements
    assert "pytest" not in requirements
    assert "ruff" not in requirements
