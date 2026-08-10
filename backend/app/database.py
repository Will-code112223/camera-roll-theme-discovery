from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import DB_PATH


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    taken_at TEXT,
    city TEXT,
    camera TEXT,
    width INTEGER,
    height INTEGER,
    thumb_blob BLOB,
    source_blob BLOB,
    annotation_json TEXT,
    skipped INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS photo_embeddings (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    embedding_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skim_batches (
    batch_key TEXT PRIMARY KEY,
    photo_count INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS photo_skims (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    batch_key TEXT NOT NULL REFERENCES skim_batches(batch_key) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS clusters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK(kind IN ('temporal', 'spatial', 'subject')),
    label TEXT NOT NULL,
    start_at TEXT,
    end_at TEXT,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS photo_clusters (
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    cluster_id INTEGER NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
    PRIMARY KEY (photo_id, cluster_id)
);

CREATE TABLE IF NOT EXISTS reflections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    asked_after_stage TEXT NOT NULL,
    target_cluster_id INTEGER REFERENCES clusters(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    statement TEXT NOT NULL,
    tension TEXT,
    confidence TEXT NOT NULL,
    commonness_estimate INTEGER NOT NULL CHECK(commonness_estimate BETWEEN 1 AND 5),
    model_scores_json TEXT NOT NULL DEFAULT '{}',
    is_speculative INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
    photo_id INTEGER REFERENCES photos(id) ON DELETE SET NULL,
    reflection_id INTEGER REFERENCES reflections(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK(kind IN ('support', 'contradict')),
    note TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weightings (
    theme_id INTEGER PRIMARY KEY REFERENCES themes(id) ON DELETE CASCADE,
    significance INTEGER NOT NULL DEFAULT 3 CHECK(significance BETWEEN 1 AND 5),
    growth_meaningful INTEGER NOT NULL DEFAULT 3 CHECK(growth_meaningful BETWEEN 1 AND 5),
    is_mine INTEGER NOT NULL DEFAULT 0
);
"""


def ensure_parent() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    ensure_parent()
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    with connection() as db:
        db.executescript(SCHEMA)


def json_load(value: str | None, fallback: Any = None) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def setting(db: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json_load(row["value"], default) if row else default


def put_setting(db: sqlite3.Connection, key: str, value: Any) -> None:
    db.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )
