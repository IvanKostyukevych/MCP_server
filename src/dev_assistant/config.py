"""Configuration from environment variables (no hardcoded secrets)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_NOTES_DIR = Path(__file__).resolve().parents[2] / "notes"


@dataclass(frozen=True)
class Settings:
    notes_dir: Path
    github_token: str | None
    http_timeout: float


def load_settings() -> Settings:
    notes_dir = Path(os.environ.get("NOTES_DIR") or DEFAULT_NOTES_DIR).expanduser().resolve()
    token = os.environ.get("GITHUB_TOKEN") or None
    timeout = float(os.environ.get("HTTP_TIMEOUT", "10"))
    return Settings(notes_dir=notes_dir, github_token=token, http_timeout=timeout)
