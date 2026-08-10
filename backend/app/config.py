from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[2]


def _local_setting(name: str, default: str | None = None) -> str | None:
    # The local .env is authoritative when it contains the setting. Re-reading it
    # here lets a user correct a key or model without restarting the app.
    file_values = dotenv_values(ROOT / ".env")
    value = file_values.get(name) if name in file_values else os.getenv(name, default)
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


DB_PATH = Path(_local_setting("CAMERA_ROLL_DB", str(ROOT / "backend" / "data" / "camera_roll.db")) or str(ROOT / "backend" / "data" / "camera_roll.db"))
AUDIT_PATH = Path(_local_setting("CAMERA_ROLL_AUDIT", str(ROOT / "backend" / "data" / "outbound_audit.jsonl")) or str(ROOT / "backend" / "data" / "outbound_audit.jsonl"))
CLAUDE_MODEL = _local_setting("ANTHROPIC_MODEL", "claude-sonnet-4-6") or "claude-sonnet-4-6"
# The skim sees only compact contact sheets. Keep it separate so it can use a lower-cost model.
CLAUDE_SKIM_MODEL = _local_setting("ANTHROPIC_SKIM_MODEL", "claude-haiku-4-5-20251001") or "claude-haiku-4-5-20251001"


def anthropic_api_key() -> str | None:
    return _local_setting("ANTHROPIC_API_KEY")


def claude_model(*, skim: bool = False) -> str:
    if skim:
        return _local_setting("ANTHROPIC_SKIM_MODEL", "claude-haiku-4-5-20251001") or "claude-haiku-4-5-20251001"
    return _local_setting("ANTHROPIC_MODEL", "claude-sonnet-4-6") or "claude-sonnet-4-6"


ABSTRACT_VIRTUES = {
    "resilience", "perseverance", "leadership", "passion", "dedication", "empathy",
    "growth mindset", "determination", "hard work", "overcoming adversity",
}
