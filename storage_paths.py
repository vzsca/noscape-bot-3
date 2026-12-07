"""Persistent data directory resolution."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def data_path(filename: str) -> Path:
    configured = os.getenv("NOSCAPE_DATA_DIR", "").strip()
    base = Path(configured).expanduser() if configured else ROOT
    base.mkdir(parents=True, exist_ok=True)
    return base / filename
