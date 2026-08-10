from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from PIL import ExifTags, Image, ImageDraw, ImageOps

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # Pillow still supports the formats installed locally.
    pass

from .config import ABSTRACT_VIRTUES, AUDIT_PATH, anthropic_api_key, claude_model
from .database import connection, json_load, put_setting, setting


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
MAX_SOURCE_EDGE = 1800
MAX_THUMB_EDGE = 520
MIN_THEME_PHOTOS = 3
INTERVIEW_QUESTION_LIMIT = 5
INTERVIEW_VERSION = 2
SKIM_TILE_EDGE = 160
SKIM_COLUMNS = 5
SKIM_ROWS = 4
SKIM_SHEETS_PER_REQUEST = 4
APPLE_PHOTOS_PREFIX = "apple-photos/"
APPLE_EXPORT_BATCH_SIZE = 25

PHOTO_ANNOTATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "setting": {"type": "string"},
        "activity": {"type": "string"},
        "objects": {"type": "array", "items": {"type": "string"}},
        "people_count": {"type": "integer", "minimum": 0},
        "is_of_a_person_alone": {"type": "boolean"},
        "mood_signals": {"type": "array", "items": {"type": "string"}},
        "photo_intent": {
            "type": "string",
            "enum": ["documentation", "aesthetic", "social", "reference", "unclear"],
        },
    },
    "required": [
        "setting", "activity", "objects", "people_count", "is_of_a_person_alone",
        "mood_signals", "photo_intent",
    ],
}

# Skim results are deliberately broad and observable. A skim is not a per-photo
# annotation and must never make claims about identity, emotion, or values.
SKIM_BATCH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "observations": {
            "type": "array",
            "minItems": 0,
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "label": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["setting", "activity", "object", "photo_intent", "visual_change", "coverage"],
                    },
                    "observation": {"type": "string"},
                    "evidence_photo_ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 6,
                        "items": {"type": "integer"},
                    },
                },
                "required": ["label", "kind", "observation", "evidence_photo_ids"],
            },
        },
        "limitations": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
    },
    "required": ["observations", "limitations"],
}

SKIM_BRIEFING_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "headline": {"type": "string"},
        "signals": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "label": {"type": "string"},
                    "observation": {"type": "string"},
                    "evidence_photo_ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 6,
                        "items": {"type": "integer"},
                    },
                },
                "required": ["label", "observation", "evidence_photo_ids"],
            },
        },
        "limitations": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
    },
    "required": ["headline", "signals", "limitations"],
}

QUESTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "question": {"type": "string"},
        "target_cluster_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
    },
    "required": ["question", "target_cluster_id"],
}

THEME_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "themes": {
            "type": "array",
            "minItems": 5,
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "statement": {"type": "string"},
                    "tension": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "commonness_estimate": {"type": "integer", "minimum": 1, "maximum": 5},
                    "is_speculative": {"type": "boolean"},
                    "speculative_basis": {
                        "type": "string",
                        "enum": ["none", "negative_space", "photo_reflection_contradiction"],
                    },
                    "model_scores": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "recurrence": {"type": "integer", "minimum": 1, "maximum": 5},
                            "evidence_strength": {"type": "integer", "minimum": 1, "maximum": 5},
                            "specificity": {"type": "integer", "minimum": 1, "maximum": 5},
                            "distinctiveness": {"type": "integer", "minimum": 1, "maximum": 5},
                        },
                        "required": ["recurrence", "evidence_strength", "specificity", "distinctiveness"],
                    },
                    "evidence": {
                        "type": "array",
                        "minItems": 5,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "photo_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                                "reflection_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                                "kind": {"type": "string", "enum": ["support", "contradict"]},
                                "note": {"type": "string"},
                            },
                            "required": ["photo_id", "reflection_id", "kind", "note"],
                        },
                    },
                },
                "required": [
                    "statement", "tension", "confidence", "commonness_estimate", "is_speculative", "speculative_basis",
                    "model_scores", "evidence",
                ],
            },
        }
    },
    "required": ["themes"],
}

ALTERNATIVE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "alternatives": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "source_index": {"type": "integer", "minimum": 0, "maximum": 4},
                    "statement": {"type": "string"},
                    "tension": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "commonness_estimate": {"type": "integer", "minimum": 1, "maximum": 3},
                    "model_scores": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "recurrence": {"type": "integer", "minimum": 1, "maximum": 5},
                            "evidence_strength": {"type": "integer", "minimum": 1, "maximum": 5},
                            "specificity": {"type": "integer", "minimum": 1, "maximum": 5},
                            "distinctiveness": {"type": "integer", "minimum": 1, "maximum": 5},
                        },
                        "required": ["recurrence", "evidence_strength", "specificity", "distinctiveness"],
                    },
                },
                "required": ["source_index", "statement", "tension", "confidence", "commonness_estimate", "model_scores"],
            },
        }
    },
    "required": ["alternatives"],
}


class PipelineError(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _audit(operation: str, model: str, request_fingerprint: str, status: str, **extra: Any) -> None:
    """The audit intentionally contains no prompt, photo, location, or file-path data."""
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "at": now(),
        "operation": operation,
        "model": model,
        "request_sha256": request_fingerprint,
        "status": status,
        **{key: value for key, value in extra.items() if value is not None},
    }
    with AUDIT_PATH.open("a", encoding="utf-8") as audit_file:
        audit_file.write(json.dumps(entry) + "\n")


def _fingerprint(operation: str, prompt: str, item_count: int = 0) -> str:
    # Hashing makes calls inspectable without copying the personal contents into the audit log.
    return hashlib.sha256(f"{operation}|{item_count}|{prompt}".encode("utf-8")).hexdigest()


def _anthropic_client():
    api_key = anthropic_api_key()
    if not api_key:
        raise PipelineError("Add ANTHROPIC_API_KEY to .env before running an AI analysis stage.")
    try:
        from anthropic import Anthropic
    except ImportError as exc:
        raise PipelineError("The Anthropic package is not installed. Run the setup steps in README.md.") from exc
    return Anthropic(api_key=api_key)


def _anthropic_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize JSON Schema to the subset supported by Anthropic structured outputs."""
    try:
        from anthropic import transform_schema
    except ImportError as exc:
        raise PipelineError("The Anthropic package is not installed. Run the setup steps in README.md.") from exc
    return transform_schema(schema)


def _model_error_message(operation: str, error: Exception) -> str:
    if isinstance(error, PipelineError):
        return str(error)
    error_name = type(error).__name__
    label = operation.replace("_", " ").capitalize()
    if error_name == "AuthenticationError":
        return "Anthropic rejected the API key. Update ANTHROPIC_API_KEY in .env and try again."
    if error_name in {"NotFoundError", "PermissionDeniedError"}:
        return "The configured Anthropic model is unavailable for this API key. Check ANTHROPIC_MODEL in .env and try again."
    if error_name == "RateLimitError":
        return "Anthropic rate or credit limits stopped the analysis. Check the Anthropic account, then retry this batch."
    if error_name in {"APIConnectionError", "APITimeoutError"}:
        return "The app could not reach Anthropic. Check the internet connection and try again."
    if error_name == "BadRequestError":
        return "Anthropic rejected the analysis request. Check the configured model and try again."
    if isinstance(error, json.JSONDecodeError):
        return "Claude returned an unreadable structured response. Retry this photo."
    return f"{label} could not finish ({error_name}). Check the local audit and try again."


def _claude_content(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate the internal model-content shape to the Anthropic Messages API."""
    translated: list[dict[str, Any]] = []
    for item in content:
        if item["type"] == "input_text":
            translated.append({"type": "text", "text": item["text"]})
        elif item["type"] == "input_image":
            data_url = item["image_url"]
            if not data_url.startswith("data:image/jpeg;base64,"):
                raise PipelineError("The local working image must be a JPEG data URL.")
            translated.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": data_url.split(",", 1)[1],
                },
            })
        else:
            raise PipelineError("Unsupported local model-content block.")
    return translated


def _model_json(
    operation: str,
    model: str,
    instruction: str,
    content: list[dict[str, Any]],
    schema_name: str,
    schema: dict[str, Any],
    item_count: int = 0,
    max_tokens: int = 8192,
) -> dict[str, Any]:
    digest = _fingerprint(operation, instruction, item_count)
    try:
        client = _anthropic_client()
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=instruction,
            messages=[{"role": "user", "content": _claude_content(content)}],
            output_config={
                "format": {
                    "type": "json_schema",
                    "schema": _anthropic_schema(schema),
                }
            },
        )
        if response.stop_reason in {"refusal", "max_tokens"}:
            raise PipelineError(f"Claude stopped with {response.stop_reason}.")
        text = "".join(block.text for block in response.content if getattr(block, "type", None) == "text")
        result = json.loads(text)
        usage = getattr(response, "usage", None)
        _audit(
            operation,
            model,
            digest,
            "completed",
            response_id=getattr(response, "id", None),
            item_count=item_count,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
        )
        return result
    except Exception as exc:
        _audit(operation, model, digest, "failed", error_type=type(exc).__name__, item_count=item_count)
        raise PipelineError(_model_error_message(operation, exc)) from exc


def _local_annotation_embeddings(texts: list[str]) -> list[list[float]]:
    """Keep subject vectors on-device; they describe annotation text, never faces or identity."""
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
    except ImportError as exc:
        raise PipelineError("The local clustering package is not installed. Run the setup steps in README.md.") from exc
    if not texts:
        return []
    vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), token_pattern=r"(?u)\b\w[\w -]{1,}\b")
    return vectorizer.fit_transform(texts).toarray().tolist()


def _fraction_to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            return float(value[0]) / float(value[1])
        except (TypeError, ValueError, IndexError, ZeroDivisionError):
            return 0.0


def _gps_decimal(parts: Any, direction: Any) -> float | None:
    if not parts or len(parts) < 3:
        return None
    degrees, minutes, seconds = (_fraction_to_float(piece) for piece in parts[:3])
    decimal = degrees + minutes / 60 + seconds / 3600
    direction = direction.decode() if isinstance(direction, bytes) else str(direction or "")
    return -decimal if direction.upper() in {"S", "W"} else decimal


def _image_metadata(image: Image.Image, use_location: bool) -> tuple[str | None, str | None, str | None]:
    exif = image.getexif()
    timestamp = exif.get(36867) or exif.get(306)
    taken_at = None
    if timestamp:
        try:
            taken_at = datetime.strptime(str(timestamp), "%Y:%m:%d %H:%M:%S").isoformat()
        except ValueError:
            pass
    make, model = exif.get(271), exif.get(272)
    camera = " ".join(str(value).strip() for value in (make, model) if value).strip() or None
    city = None
    # Coordinates only exist inside this function. They are never saved or sent to a network service.
    if use_location:
        try:
            gps = exif.get_ifd(34853)
            latitude = _gps_decimal(gps.get(2), gps.get(1))
            longitude = _gps_decimal(gps.get(4), gps.get(3))
            if latitude is not None and longitude is not None:
                try:
                    import reverse_geocoder as rg

                    city = rg.search((latitude, longitude), mode=1)[0].get("name")
                except Exception:
                    city = None
        except (KeyError, AttributeError):
            city = None
    return taken_at, city, camera


def _jpeg_bytes(image: Image.Image, max_edge: int, quality: int) -> bytes:
    output = io.BytesIO()
    copy = image.copy()
    copy.thumbnail((max_edge, max_edge))
    copy.convert("RGB").save(output, format="JPEG", quality=quality, optimize=True)
    return output.getvalue()


def _ingest_raw_photo(db: Any, raw: bytes, reference: str, use_location: bool, keep_source: bool = True) -> tuple[str, datetime | None]:
    """Persist a safe local working copy. `reference` must never be an absolute Apple Photos path."""
    if Path(reference).suffix.lower() not in IMAGE_EXTENSIONS:
        return "ignored", None
    if db.execute("SELECT id FROM photos WHERE path = ?", (reference,)).fetchone():
        return "duplicate", None
    try:
        with Image.open(io.BytesIO(raw)) as source:
            taken_at, city, camera = _image_metadata(source, use_location)
            normalized = ImageOps.exif_transpose(source).convert("RGB")
            width, height = normalized.size
            thumb_blob = _jpeg_bytes(normalized, MAX_THUMB_EDGE, 80)
            source_blob = _jpeg_bytes(normalized, MAX_SOURCE_EDGE, 88) if keep_source else None
        db.execute(
            """INSERT INTO photos(path, taken_at, city, camera, width, height, thumb_blob, source_blob, skipped)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (reference, taken_at, city, camera, width, height, thumb_blob, source_blob),
        )
        return "inserted", datetime.fromisoformat(taken_at) if taken_at else None
    except Exception:
        db.execute("INSERT INTO photos(path, skipped) VALUES(?, 1)", (reference,))
        return "skipped", None


def _ingest_result(inserted: int, skipped: int, duplicates: int, dates: list[datetime], use_location: bool) -> dict[str, Any]:
    return {
        "inserted": inserted,
        "skipped": skipped,
        "duplicates": duplicates,
        "date_range": {
            "start": min(dates).date().isoformat() if dates else None,
            "end": max(dates).date().isoformat() if dates else None,
        },
        "location_used": bool(use_location),
    }


def ingest_uploads(files: Iterable[Any], use_location: bool, source_mode: str = "selection") -> dict[str, Any]:
    inserted = skipped = duplicates = 0
    dates: list[datetime] = []
    with connection() as db:
        put_setting(db, "location_permission", bool(use_location))
        for upload in files:
            reference = getattr(upload, "filename", "untitled-photo") or "untitled-photo"
            try:
                status, taken_at = _ingest_raw_photo(db, upload.file.read(), reference, use_location)
            except Exception:
                status, taken_at = "skipped", None
            if status == "inserted":
                inserted += 1
                if taken_at:
                    dates.append(taken_at)
            elif status == "duplicate":
                duplicates += 1
            elif status == "skipped":
                skipped += 1
        put_setting(db, "last_ingest", {"at": now(), "location_used": bool(use_location), "source_mode": "library" if source_mode == "library" else "selection"})
    return _ingest_result(inserted, skipped, duplicates, dates, use_location)


def _apple_reference(media_id: str) -> str:
    # Keep a local Photos identifier for a later optional deep read, never an absolute filesystem path.
    token = base64.urlsafe_b64encode(media_id.encode("utf-8")).decode("ascii").rstrip("=")
    return f"{APPLE_PHOTOS_PREFIX}{token}.jpg"


def _apple_media_id(reference: str) -> str | None:
    if not reference.startswith(APPLE_PHOTOS_PREFIX) or not reference.endswith(".jpg"):
        return None
    token = reference[len(APPLE_PHOTOS_PREFIX):-4]
    try:
        return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8")
    except (UnicodeDecodeError, ValueError):
        return None


def _run_applescript(script: str, timeout: int = 120) -> str:
    if os.uname().sysname != "Darwin":
        raise PipelineError("Connecting to Apple Photos is available only on macOS.")
    completed = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout, check=False)
    if completed.returncode:
        detail = (completed.stderr or completed.stdout or "Apple Photos did not respond.").strip()
        raise PipelineError(f"Apple Photos could not be reached: {detail}")
    return completed.stdout.strip()


def _apple_media_ids() -> list[str]:
    script = '''tell application "Photos"
set AppleScript's text item delimiters to linefeed
return (id of every media item) as text
end tell'''
    return [item.strip() for item in _run_applescript(script).splitlines() if item.strip()]


def apple_photos_status() -> dict[str, Any]:
    media_ids = _apple_media_ids()
    return {"available": True, "media_count": len(media_ids)}


def _apple_string(value: str) -> str:
    return json.dumps(value)


def _export_apple_batch(media_ids: list[str], export_root: Path) -> None:
    lines = ['tell application "Photos"']
    for index, media_id in enumerate(media_ids):
        destination = str(export_root / str(index)) + "/"
        lines.extend([
            "try",
            f"export {{media item id {_apple_string(media_id)}}} to POSIX file {_apple_string(destination)} without using originals",
            "end try",
        ])
    lines.append("end tell")
    _run_applescript("\n".join(lines), timeout=180)


def ingest_apple_photos(use_location: bool) -> dict[str, Any]:
    """Create thumbnails directly from the local Apple Photos library without persisting originals or source paths."""
    media_ids = _apple_media_ids()
    inserted = skipped = duplicates = 0
    dates: list[datetime] = []
    with connection() as db:
        put_setting(db, "location_permission", bool(use_location))
    for start in range(0, len(media_ids), APPLE_EXPORT_BATCH_SIZE):
        batch = media_ids[start:start + APPLE_EXPORT_BATCH_SIZE]
        with tempfile.TemporaryDirectory(prefix="camera-roll-photos-") as temporary_dir:
            export_root = Path(temporary_dir)
            for index in range(len(batch)):
                (export_root / str(index)).mkdir()
            _export_apple_batch(batch, export_root)
            with connection() as db:
                for index, media_id in enumerate(batch):
                    candidates = [path for path in (export_root / str(index)).rglob("*") if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS]
                    if not candidates:
                        skipped += 1
                        continue
                    try:
                        status, taken_at = _ingest_raw_photo(db, candidates[0].read_bytes(), _apple_reference(media_id), use_location, keep_source=False)
                    except Exception:
                        status, taken_at = "skipped", None
                    if status == "inserted":
                        inserted += 1
                        if taken_at:
                            dates.append(taken_at)
                    elif status == "duplicate":
                        duplicates += 1
                    elif status == "skipped":
                        skipped += 1
    with connection() as db:
        put_setting(db, "last_ingest", {"at": now(), "location_used": bool(use_location), "source_mode": "apple_photos"})
    return _ingest_result(inserted, skipped, duplicates, dates, use_location)


def _apple_working_copies(rows: list[Any]) -> dict[int, bytes]:
    """Fetch only the Apple Photos items selected for a deeper pass; do not persist the rendered file."""
    requested = [(row["id"], _apple_media_id(row["path"])) for row in rows]
    requested = [(photo_id, media_id) for photo_id, media_id in requested if media_id]
    copies: dict[int, bytes] = {}
    for start in range(0, len(requested), APPLE_EXPORT_BATCH_SIZE):
        batch = requested[start:start + APPLE_EXPORT_BATCH_SIZE]
        with tempfile.TemporaryDirectory(prefix="camera-roll-deep-read-") as temporary_dir:
            export_root = Path(temporary_dir)
            for index in range(len(batch)):
                (export_root / str(index)).mkdir()
            _export_apple_batch([media_id for _, media_id in batch], export_root)
            for index, (photo_id, _) in enumerate(batch):
                candidates = [path for path in (export_root / str(index)).rglob("*") if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS]
                if not candidates:
                    continue
                try:
                    with Image.open(candidates[0]) as source:
                        copies[photo_id] = _jpeg_bytes(ImageOps.exif_transpose(source).convert("RGB"), MAX_SOURCE_EDGE, 88)
                except Exception:
                    continue
    return copies


def _contact_sheet(rows: list[Any]) -> bytes:
    """Create a low-resolution local contact sheet labeled only with internal photo IDs."""
    width = SKIM_COLUMNS * SKIM_TILE_EDGE
    height = SKIM_ROWS * SKIM_TILE_EDGE
    sheet = Image.new("RGB", (width, height), "#171514")
    draw = ImageDraw.Draw(sheet)
    for index, row in enumerate(rows):
        x = (index % SKIM_COLUMNS) * SKIM_TILE_EDGE
        y = (index // SKIM_COLUMNS) * SKIM_TILE_EDGE
        with Image.open(io.BytesIO(row["thumb_blob"])) as image:
            tile = ImageOps.contain(image.convert("RGB"), (SKIM_TILE_EDGE, SKIM_TILE_EDGE))
        left = x + (SKIM_TILE_EDGE - tile.width) // 2
        top = y + (SKIM_TILE_EDGE - tile.height) // 2
        sheet.paste(tile, (left, top))
        label = f"P{row['id']}"
        draw.rectangle((x + 4, y + 4, x + 12 + len(label) * 7, y + 20), fill="#171514")
        draw.text((x + 7, y + 7), label, fill="#fffaf0")
    return _jpeg_bytes(sheet, max(width, height), 72)


def _skim_batch_instruction() -> str:
    return """You are skimming compact contact sheets from one student's private camera roll.
Return JSON only. Each tile carries a small P<number> label; use only those exact labels as evidence photo IDs.

Report broad, visible patterns only: repeated physical settings, activities, objects, framing, or apparent photo intent. You may also note a visual change within this chronological group, but only if it is actually visible. An observation must name what is visible, not what it means about the student.

Hard constraints:
- Do not infer emotion, personality, values, identity, relationships, age, race, gender, or socioeconomic status.
- Do not identify, compare, recognize, count across, or group faces or people. Do not use identities such as family, friend, teammate, or partner.
- Do not state a personal theme, growth arc, or conclusion. Do not use abstract virtue labels.
- Contact sheets are low resolution. If detail is unclear, omit it rather than guessing.
- Every observation must cite one or more exact visible P<number> labels from these sheets."""


def _skim_briefing_instruction() -> str:
    return """Turn a set of thumbnail-skim observations into a short feedback briefing for a student.
Return JSON only. This is not a personality reading, a theme, or a college-application judgment.

Keep only the strongest broad signals that are directly visible and tied to exact photo IDs. Describe scenes, objects, activities, framing, or photo intent—not identity, relationship, emotion, values, or growth. Never name or infer who people are and never group or compare faces. Be careful with absences: a camera roll is not a complete record of a life.

The headline should say what the thumbnail skim made available to notice, not what it proves. The limitations should plainly acknowledge that this is a low-resolution skim and that the student decides what matters."""


def _clean_skim_observations(result: dict[str, Any], valid_photo_ids: set[int]) -> dict[str, Any]:
    observations: list[dict[str, Any]] = []
    seen: set[tuple[str, tuple[int, ...]]] = set()
    for item in result.get("observations", []) if isinstance(result, dict) else []:
        try:
            evidence_ids = [int(photo_id) for photo_id in item.get("evidence_photo_ids", []) if int(photo_id) in valid_photo_ids]
        except (TypeError, ValueError):
            evidence_ids = []
        evidence_ids = list(dict.fromkeys(evidence_ids))[:6]
        label = str(item.get("label", "")).strip()[:100]
        observation = str(item.get("observation", "")).strip()[:360]
        kind = str(item.get("kind", "coverage"))
        key = (label.lower(), tuple(evidence_ids))
        if label and observation and evidence_ids and key not in seen:
            observations.append({"label": label, "kind": kind, "observation": observation, "evidence_photo_ids": evidence_ids})
            seen.add(key)
    limitations = [str(item).strip()[:240] for item in result.get("limitations", []) if str(item).strip()][:3] if isinstance(result, dict) else []
    return {"observations": observations[:8], "limitations": limitations}


def _fallback_skim_briefing(batch_results: list[dict[str, Any]]) -> dict[str, Any]:
    signals: list[dict[str, Any]] = []
    seen: set[str] = set()
    limitations: list[str] = []
    for result in batch_results:
        for item in result.get("observations", []):
            key = item["label"].lower()
            if key not in seen and len(signals) < 6:
                signals.append({
                    "label": item["label"],
                    "observation": item["observation"],
                    "evidence_photo_ids": item["evidence_photo_ids"],
                })
                seen.add(key)
        limitations.extend(result.get("limitations", []))
    if not signals:
        signals = [{
            "label": "A broad visual scan",
            "observation": "The thumbnail skim did not produce a reliable repeated visual signal yet. A closer look at a small, time-spread set of photos may be more useful.",
            "evidence_photo_ids": [],
        }]
    return {
        "headline": "A compact thumbnail skim surfaced a few visible things to notice—not conclusions about you.",
        "signals": signals,
        "limitations": list(dict.fromkeys(limitations + ["These are low-resolution visual observations. Your own context determines what, if anything, matters."]))[:4],
    }


def _build_skim_briefing() -> dict[str, Any]:
    with connection() as db:
        batch_results = [json_load(row["result_json"], {}) for row in db.execute("SELECT result_json FROM skim_batches ORDER BY created_at, batch_key").fetchall()]
        valid_ids = {row["id"] for row in db.execute("SELECT id FROM photos WHERE skipped = 0").fetchall()}
    batch_results = [_clean_skim_observations(result, valid_ids) for result in batch_results]
    if not batch_results:
        raise PipelineError("There are no thumbnail-skim results to summarize yet.")
    source = json.dumps({"thumbnail_skim_observations": batch_results}, ensure_ascii=False)
    skim_model = claude_model(skim=True)
    try:
        generated = _model_json(
            "summarize_camera_roll_skim",
            skim_model,
            _skim_briefing_instruction(),
            [{"type": "input_text", "text": source}],
            "camera_roll_skim_briefing",
            SKIM_BRIEFING_SCHEMA,
            item_count=len(batch_results),
            max_tokens=1200,
        )
        cleaned = _clean_skim_observations({"observations": generated.get("signals", []), "limitations": generated.get("limitations", [])}, valid_ids)
        briefing = {
            "headline": str(generated.get("headline", "")).strip()[:300],
            "signals": [{key: item[key] for key in ("label", "observation", "evidence_photo_ids")} for item in cleaned["observations"]],
            "limitations": cleaned["limitations"],
        }
        if not briefing["headline"] or not briefing["signals"]:
            return _fallback_skim_briefing(batch_results)
        return briefing
    except PipelineError:
        # Preserve the already-earned, per-batch visual observations if a second text-only call fails.
        return _fallback_skim_briefing(batch_results)


def skim_camera_roll() -> dict[str, Any]:
    """Skim all unskimmed photos as small local contact sheets, then save a student-facing briefing."""
    with connection() as db:
        pending = db.execute(
            """SELECT p.id, p.taken_at, p.thumb_blob FROM photos p
               LEFT JOIN photo_skims s ON s.photo_id = p.id
               WHERE p.skipped = 0 AND p.thumb_blob IS NOT NULL AND s.photo_id IS NULL
               ORDER BY CASE WHEN p.taken_at IS NULL THEN 1 ELSE 0 END, p.taken_at, p.id"""
        ).fetchall()
    created_batches = 0
    skim_model = claude_model(skim=True)
    photos_per_request = SKIM_COLUMNS * SKIM_ROWS * SKIM_SHEETS_PER_REQUEST
    for start in range(0, len(pending), photos_per_request):
        chunk = list(pending[start:start + photos_per_request])
        sheets = [chunk[offset:offset + SKIM_COLUMNS * SKIM_ROWS] for offset in range(0, len(chunk), SKIM_COLUMNS * SKIM_ROWS)]
        batch_key = "skim-" + hashlib.sha256(",".join(str(row["id"]) for row in chunk).encode("utf-8")).hexdigest()[:20]
        content: list[dict[str, Any]] = [{
            "type": "input_text",
            "text": "These contact sheets are in chronological order. Skim only broad, directly visible signals and cite the P<number> labels.",
        }]
        for sheet in sheets:
            image_url = "data:image/jpeg;base64," + base64.b64encode(_contact_sheet(sheet)).decode("ascii")
            content.append({"type": "input_image", "image_url": image_url})
        result = _model_json(
            "skim_camera_roll_thumbnails",
            skim_model,
            _skim_batch_instruction(),
            content,
            "camera_roll_thumbnail_skim",
            SKIM_BATCH_SCHEMA,
            item_count=len(chunk),
            max_tokens=1400,
        )
        cleaned = _clean_skim_observations(result, {row["id"] for row in chunk})
        with connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO skim_batches(batch_key, photo_count, result_json) VALUES (?, ?, ?)",
                (batch_key, len(chunk), json.dumps(cleaned)),
            )
            db.executemany(
                "INSERT OR REPLACE INTO photo_skims(photo_id, batch_key) VALUES (?, ?)",
                [(row["id"], batch_key) for row in chunk],
            )
        created_batches += 1
    briefing = _build_skim_briefing()
    with connection() as db:
        total = db.execute("SELECT COUNT(*) AS count FROM photos WHERE skipped = 0").fetchone()["count"]
        skimmed = db.execute("SELECT COUNT(*) AS count FROM photo_skims").fetchone()["count"]
        payload = {
            **briefing,
            "completed_at": now(),
            "photos_skimmed": skimmed,
            "photos_total": total,
            "model": skim_model,
        }
        put_setting(db, "skim_briefing", payload)
    return {"processed": len(pending), "batches": created_batches, "briefing": payload}


def _annotation_instruction() -> str:
    return """You are annotating one camera-roll photo for a private reflection tool. Return only the requested JSON.
Describe only visible, observable content. Do not infer emotion, personality, values, relationships, age, identity, race, gender, or socioeconomic status. Do not name or identify anyone. Do not recognize, compare, or group faces. `mood_signals` must describe observable posture, lighting, color, framing, or visual density only. `photo_intent` is an evidence-limited guess about why the image was made: documentation, aesthetic, social, reference, or unclear. If uncertain, use unclear."""


def annotate_pending(limit: int | None = None) -> dict[str, Any]:
    with connection() as db:
        # Date order lets a capped batch cover the available roll rather than only the newest or oldest photos.
        pending = db.execute(
            """SELECT id, path, source_blob FROM photos
               WHERE skipped = 0 AND annotation_json IS NULL
               ORDER BY CASE WHEN taken_at IS NULL THEN 1 ELSE 0 END, taken_at, id"""
        ).fetchall()
    pending_count = len(pending)
    if limit is not None and pending_count > limit:
        if limit == 1:
            photos = [pending[0]]
        else:
            # Evenly spaced indices preserve the roll's time course in the first inexpensive pass.
            photos = [pending[round(index * (pending_count - 1) / (limit - 1))] for index in range(limit)]
    else:
        photos = pending
    apple_copies = _apple_working_copies([photo for photo in photos if photo["source_blob"] is None and str(photo["path"]).startswith(APPLE_PHOTOS_PREFIX)])
    annotated = failed = 0
    model = claude_model()
    model_error: str | None = None
    for photo in photos:
        working_copy = photo["source_blob"] or apple_copies.get(photo["id"])
        if not working_copy:
            failed += 1
            continue
        image_url = "data:image/jpeg;base64," + base64.b64encode(working_copy).decode("ascii")
        try:
            result = _model_json(
                "annotate_photo",
                model,
                _annotation_instruction(),
                [
                    {"type": "input_text", "text": "Annotate this image using the JSON schema."},
                    {"type": "input_image", "image_url": image_url},
                ],
                "photo_annotation",
                PHOTO_ANNOTATION_SCHEMA,
                item_count=1,
            )
            with connection() as db:
                db.execute("UPDATE photos SET annotation_json = ? WHERE id = ?", (json.dumps(result), photo["id"]))
            annotated += 1
        except PipelineError as exc:
            failed += 1
            model_error = str(exc)
            # Authentication, model, network, and credit failures affect the whole
            # batch. Stop after one failure instead of repeating a doomed paid call.
            break
    if annotated == 0 and model_error:
        raise PipelineError(model_error)
    if annotated == 0 and failed:
        raise PipelineError("The selected photos could not be prepared for analysis. Re-select them and try again.")
    return {
        "annotated": annotated,
        "failed": failed,
        "remaining": pending_count - annotated,
        "error": model_error,
    }


def _annotation_text(annotation: dict[str, Any]) -> str:
    return " | ".join(
        filter(
            None,
            [annotation.get("setting"), annotation.get("activity"), ", ".join(annotation.get("objects", [])), annotation.get("photo_intent")],
        )
    )


def _cosine(first: list[float], second: list[float]) -> float:
    dot = sum(a * b for a, b in zip(first, second))
    a_norm = math.sqrt(sum(a * a for a in first))
    b_norm = math.sqrt(sum(b * b for b in second))
    return dot / (a_norm * b_norm) if a_norm and b_norm else 0.0


def _month(date_value: str | None) -> str | None:
    return date_value[:7] if date_value else None


def _parse_date(date_value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(date_value) if date_value else None
    except ValueError:
        return None


def _subject_terms(annotations: list[dict[str, Any]]) -> list[str]:
    terms = Counter()
    ignored = {"person", "people", "photo", "image", "room", "indoor", "outdoor", "unclear"}
    for annotation in annotations:
        for item in annotation.get("objects", []):
            clean = re.sub(r"[^a-z0-9 -]", "", item.lower()).strip()
            if clean and clean not in ignored:
                terms[clean] += 1
    return [term for term, _ in terms.most_common(3)]


def _cluster_insert(db: Any, kind: str, label: str, photo_ids: list[int], start: str | None, end: str | None, details: dict[str, Any]) -> int:
    cursor = db.execute(
        "INSERT INTO clusters(kind, label, start_at, end_at, details_json) VALUES (?, ?, ?, ?, ?)",
        (kind, label, start, end, json.dumps(details)),
    )
    cluster_id = cursor.lastrowid
    db.executemany("INSERT INTO photo_clusters(photo_id, cluster_id) VALUES (?, ?)", [(photo_id, cluster_id) for photo_id in photo_ids])
    return int(cluster_id)


def cluster_photos() -> dict[str, int]:
    with connection() as db:
        photos = db.execute("SELECT id, taken_at, city, annotation_json FROM photos WHERE skipped = 0 AND annotation_json IS NOT NULL").fetchall()
        db.execute("DELETE FROM clusters")
        existing_embeddings = {
            row["photo_id"]: json_load(row["embedding_json"], [])
            for row in db.execute("SELECT photo_id, embedding_json FROM photo_embeddings").fetchall()
        }

    missing = [photo for photo in photos if photo["id"] not in existing_embeddings]
    if missing:
        embeddings = _local_annotation_embeddings([_annotation_text(json_load(photo["annotation_json"], {})) for photo in missing])
        with connection() as db:
            db.executemany(
                "INSERT OR REPLACE INTO photo_embeddings(photo_id, embedding_json) VALUES (?, ?)",
                [(photo["id"], json.dumps(vector)) for photo, vector in zip(missing, embeddings)],
            )
        existing_embeddings.update({photo["id"]: vector for photo, vector in zip(missing, embeddings)})

    temporal = spatial = subject = 0
    with connection() as db:
        dated = sorted((photo for photo in photos if _parse_date(photo["taken_at"])), key=lambda item: item["taken_at"])
        sessions: list[list[Any]] = []
        for photo in dated:
            if not sessions:
                sessions.append([photo])
                continue
            previous = _parse_date(sessions[-1][-1]["taken_at"])
            current = _parse_date(photo["taken_at"])
            if previous and current and (current - previous).days > 10:
                sessions.append([photo])
            else:
                sessions[-1].append(photo)
        for session in sessions:
            if len(session) < 2:
                continue
            start, end = session[0]["taken_at"], session[-1]["taken_at"]
            place = next((entry["city"] for entry in session if entry["city"]), None)
            label = f"{place + ' - ' if place else ''}{_parse_date(start).strftime('%b %-d, %Y')} to {_parse_date(end).strftime('%b %-d, %Y')}"
            _cluster_insert(db, "temporal", label, [entry["id"] for entry in session], start, end, {"count": len(session)})
            temporal += 1

        cities: dict[str, list[Any]] = defaultdict(list)
        for photo in photos:
            if photo["city"]:
                cities[photo["city"]].append(photo)
        for city, group in cities.items():
            if len(group) < 3:
                continue
            group_dates = sorted((item["taken_at"] for item in group if item["taken_at"]))
            _cluster_insert(
                db, "spatial", f"Photos in {city}", [item["id"] for item in group],
                group_dates[0] if group_dates else None, group_dates[-1] if group_dates else None,
                {"city": city, "count": len(group), "granularity": "city"},
            )
            spatial += 1

        # Connected components of annotation embeddings: no face embeddings, no identity matching.
        unvisited = {photo["id"] for photo in photos if existing_embeddings.get(photo["id"])}
        by_id = {photo["id"]: photo for photo in photos}
        while unvisited:
            seed = unvisited.pop()
            component = {seed}
            frontier = [seed]
            while frontier:
                current = frontier.pop()
                matches = [
                    candidate for candidate in list(unvisited)
                    if _cosine(existing_embeddings[current], existing_embeddings[candidate]) >= 0.78
                ]
                for candidate in matches:
                    unvisited.remove(candidate)
                    component.add(candidate)
                    frontier.append(candidate)
            if len(component) < 2:
                continue
            members = [by_id[photo_id] for photo_id in component]
            annotations = [json_load(member["annotation_json"], {}) for member in members]
            terms = _subject_terms(annotations)
            label = " / ".join(terms) if terms else "A repeated visual subject"
            dates = sorted(item["taken_at"] for item in members if item["taken_at"])
            _cluster_insert(
                db, "subject", label, sorted(component), dates[0] if dates else None, dates[-1] if dates else None,
                {"terms": terms, "count": len(component), "method": "annotation-text embeddings"},
            )
            subject += 1
    return {"temporal": temporal, "spatial": spatial, "subject": subject, "embedded": len(missing)}


def extract_patterns() -> dict[str, Any]:
    with connection() as db:
        photos = db.execute("SELECT id, taken_at, city, annotation_json FROM photos WHERE skipped = 0 AND annotation_json IS NOT NULL").fetchall()
        clusters = db.execute("SELECT id, kind, label, start_at, end_at, details_json FROM clusters ORDER BY kind, id").fetchall()
        links = db.execute("SELECT photo_id, cluster_id FROM photo_clusters").fetchall()
        activity_list = setting(db, "activity_list", [])
    photo_by_id = {photo["id"]: photo for photo in photos}
    cluster_members: dict[int, list[Any]] = defaultdict(list)
    for link in links:
        if link["photo_id"] in photo_by_id:
            cluster_members[link["cluster_id"]].append(photo_by_id[link["photo_id"]])

    recurrence = []
    time_course = []
    for cluster in clusters:
        if cluster["kind"] != "subject":
            continue
        members = cluster_members[cluster["id"]]
        months = sorted({_month(member["taken_at"]) for member in members if _month(member["taken_at"])})
        if len(months) >= 2:
            recurrence.append({"cluster_id": cluster["id"], "label": cluster["label"], "months": months, "photo_count": len(members)})
        if months:
            counts = Counter(_month(member["taken_at"]) for member in members if _month(member["taken_at"]))
            ordered_counts = [counts[month] for month in months]
            if len(months) == 1:
                course = "appears in one recorded month"
            elif ordered_counts[-1] > ordered_counts[0]:
                course = "appears to intensify in the available roll"
            elif ordered_counts[-1] < ordered_counts[0]:
                course = "appears less often later in the available roll"
            else:
                course = "persists across the available roll"
            time_course.append({"cluster_id": cluster["id"], "label": cluster["label"], "start": months[0], "end": months[-1], "course": course, "monthly_counts": dict(counts)})

    negative_space: list[dict[str, Any]] = []
    dated = sorted((photo for photo in photos if _parse_date(photo["taken_at"])), key=lambda item: item["taken_at"])
    for first, second in zip(dated, dated[1:]):
        first_date, second_date = _parse_date(first["taken_at"]), _parse_date(second["taken_at"])
        if first_date and second_date and (second_date - first_date).days >= 90:
            negative_space.append({
                "kind": "roll_gap",
                "start": first_date.date().isoformat(),
                "end": second_date.date().isoformat(),
                "days": (second_date - first_date).days,
                "gentle_note": "A gap in photos is not evidence of absence from life; it may be worth asking about.",
            })
    object_counts = Counter()
    for photo in photos:
        for item in json_load(photo["annotation_json"], {}).get("objects", []):
            cleaned = re.sub(r"[^a-z0-9 -]", "", item.lower()).strip()
            if len(cleaned) > 2:
                object_counts[cleaned] += 1
    for object_name, count in object_counts.items():
        if count == 1:
            negative_space.append({"kind": "one_off_subject", "subject": object_name, "gentle_note": "This appears once; that does not make it unimportant."})
    annotation_text = " ".join(_annotation_text(json_load(photo["annotation_json"], {})).lower() for photo in photos)
    for activity in activity_list:
        if activity.strip() and activity.lower() not in annotation_text:
            negative_space.append({"kind": "activity_without_photo_trace", "activity": activity.strip(), "gentle_note": "No photographic trace is not a judgment about its importance."})

    patterns = {
        "recurrence": recurrence,
        "time_course": time_course,
        "negative_space": negative_space[:14],
        "method_note": "Patterns describe the available camera roll, not the student's whole life.",
        "updated_at": now(),
    }
    with connection() as db:
        put_setting(db, "patterns", patterns)
    return patterns


def set_activity_list(activities: list[str]) -> list[str]:
    cleaned = [item.strip() for item in activities if item.strip()][:30]
    with connection() as db:
        put_setting(db, "activity_list", cleaned)
    return cleaned


def _cluster_context(db: Any) -> list[dict[str, Any]]:
    rows = db.execute(
        """SELECT c.id, c.kind, c.label, c.start_at, c.end_at, COUNT(pc.photo_id) AS photo_count
           FROM clusters c LEFT JOIN photo_clusters pc ON pc.cluster_id = c.id
           GROUP BY c.id ORDER BY photo_count DESC, c.id"""
    ).fetchall()
    clusters = [dict(row) for row in rows]
    for cluster in clusters:
        members = db.execute(
            """SELECT p.id, p.taken_at, p.annotation_json
               FROM photos p JOIN photo_clusters pc ON pc.photo_id = p.id
               WHERE pc.cluster_id = ? AND p.skipped = 0
               ORDER BY COALESCE(p.taken_at, p.created_at), p.id""",
            (cluster["id"],),
        ).fetchall()
        if not members:
            cluster["sample_photos"] = []
            continue
        positions = sorted({0, len(members) // 2, len(members) - 1})
        cluster["sample_photos"] = [
            {
                "id": members[position]["id"],
                "taken_at": members[position]["taken_at"],
                "annotation": json_load(members[position]["annotation_json"], {}),
            }
            for position in positions
        ]
    return clusters


INTERVIEW_FOCUSES = (
    {
        "key": "scene",
        "instruction": "Reconstruct one specific photographed moment: what happened immediately before, during, and after it.",
    },
    {
        "key": "detail",
        "instruction": "Recover one concrete object, sound, gesture, or physical detail in a photographed scene that a stranger would miss.",
    },
    {
        "key": "expectation",
        "instruction": "Ask what the student expected in a photographed scene and what interrupted, surprised, or complicated that expectation.",
    },
    {
        "key": "choice_over_time",
        "instruction": "Compare an earlier and later occurrence of a recurring scene, then ask about one concrete choice or action that changed or stayed the same.",
    },
    {
        "key": "contradiction",
        "instruction": "Gently examine a counterexample, unresolved detail, one-off, or absence that does not fit the apparent pattern.",
    },
)


def _question_anchor(cluster: dict[str, Any]) -> str:
    for sample in cluster.get("sample_photos", []):
        annotation = sample.get("annotation", {})
        objects = annotation.get("objects", [])
        if objects and isinstance(objects[0], str):
            return objects[0]
        for field in ("activity", "setting"):
            value = annotation.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return str(cluster.get("label") or "this recurring scene")


def _negative_space_question(patterns: dict[str, Any], attempt: int = 0) -> dict[str, Any] | None:
    items = patterns.get("negative_space") or []
    if not items:
        return None
    item = items[attempt % len(items)]
    if item.get("kind") == "roll_gap":
        return {
            "target_cluster_id": None,
            "question": f"There is a {item['days']}-day photo gap from {item['start']} to {item['end']}; what concrete scene from that stretch belongs beside this roll, and what about it remains unresolved?",
        }
    if item.get("kind") == "activity_without_photo_trace":
        return {
            "target_cluster_id": None,
            "question": f"You listed {item['activity']}, but it leaves no visible photo trace here; what specific moment from it would complicate the story these photos seem to tell?",
        }
    return {
        "target_cluster_id": None,
        "question": f"{item.get('subject', 'One subject')} appears only once; what was happening in that particular scene, and why does it not fit the repeated scenes around it?",
    }


def _fallback_question(
    clusters: list[dict[str, Any]],
    patterns: dict[str, Any],
    number: int,
    attempt: int = 0,
) -> dict[str, Any]:
    slot = min(max(number, 0), INTERVIEW_QUESTION_LIMIT - 1)
    if slot == 4:
        negative_question = _negative_space_question(patterns, attempt)
        if negative_question:
            return negative_question
    if not clusters:
        questions = (
            "Choose one photo you recognize immediately: what happened just before, during, and just after it was taken?",
            "In that scene, what object, sound, gesture, or physical detail would a stranger miss?",
            "What did you expect would happen in that scene, and what actually interrupted or complicated that expectation?",
            "Compare an early photo with a later one: what did you choose to do differently, or deliberately keep the same?",
            "Which photographed moment least fits the others, and what does it leave unresolved?",
        )
        return {"target_cluster_id": None, "question": questions[slot]}

    cluster = clusters[(slot + attempt) % len(clusters)]
    anchor = _question_anchor(cluster)
    span = "across the available dates" if not cluster.get("start_at") else f"from {str(cluster['start_at'])[:10]} to {str(cluster['end_at'] or cluster['start_at'])[:10]}"
    one_or_another = "another" if attempt else "one"
    which_scene = "Which other" if attempt else "Which"
    questions = (
        f"Choose {one_or_another} of the {cluster['photo_count']} photos involving {anchor}: what happened immediately before, during, and after that particular shot?",
        f"In {one_or_another} photo involving {anchor}, what object, sound, gesture, or physical detail would a stranger miss?",
        f"In {one_or_another} scene involving {anchor}, what did you expect would happen, and what interrupted or complicated that expectation?",
        f"These photos involving {anchor} run {span}; between {one_or_another} early and later pair, what did you choose to do differently, or deliberately keep the same?",
        f"{which_scene} scene involving {anchor} least fits the others, and what does that exception leave unresolved?",
    )
    return {"target_cluster_id": cluster["id"], "question": questions[slot]}


def next_question() -> dict[str, Any]:
    with connection() as db:
        turn_count = db.execute("SELECT COUNT(*) AS count FROM reflections").fetchone()["count"]
        answer_count = db.execute(
            "SELECT COUNT(*) AS count FROM reflections WHERE answer NOT LIKE '[Skipped:%'"
        ).fetchone()["count"]
        current = setting(db, "current_question", None)
        if current and current.get("interview_version") == INTERVIEW_VERSION:
            target = current.get("target_cluster_id")
            target_still_exists = target is None or db.execute(
                "SELECT 1 FROM clusters WHERE id = ?", (target,)
            ).fetchone()
            if target_still_exists:
                return {**current, "complete": False, "count": answer_count, "turns": turn_count}
        if current:
            # Replace a persisted question from the older repetitive interview design,
            # while preserving every answer the student already chose to save.
            put_setting(db, "current_question", None)
        if answer_count >= INTERVIEW_QUESTION_LIMIT:
            return {"complete": True, "count": answer_count, "turns": turn_count}
        clusters = _cluster_context(db)
        patterns = setting(db, "patterns", {})
        answers = [dict(row) for row in db.execute(
            "SELECT question, answer FROM reflections ORDER BY id DESC LIMIT 10"
        ).fetchall()]

    question: dict[str, Any]
    focus = INTERVIEW_FOCUSES[answer_count]
    if anthropic_api_key() and clusters:
        context = json.dumps({
            "question_number": answer_count + 1,
            "question_focus": focus,
            "clusters": clusters[:10],
            "patterns": patterns,
            "earlier_questions_and_answers": answers,
        }, ensure_ascii=False)
        instruction = f"""Write question {answer_count + 1} of exactly {INTERVIEW_QUESTION_LIMIT} for a high-school student's scene-based reflective interview. Return JSON only.

This question has one job: {focus['instruction']}

Anchor the question in a visible object, activity, setting, date span, or student phrase supplied in the context. It must be meaningfully different from every earlier question. Ask for a scene, action, comparison, expectation, or unresolved exception—not a lesson, value, identity, emotion diagnosis, or theme. Never infer relationships or name people. Never imply a redemption arc or that a gap proves absence from life. Write one sentence ending with a question mark."""
        try:
            question = _model_json(
                "generate_reflection_question", claude_model(), instruction,
                [{"type": "input_text", "text": context}], "reflection_question", QUESTION_SCHEMA,
            )
            valid_ids = {item["id"] for item in clusters}
            target_cluster_id = question.get("target_cluster_id")
            if (
                (target_cluster_id is not None and target_cluster_id not in valid_ids)
                or not isinstance(question.get("question"), str)
                or "?" not in question["question"]
            ):
                question = _fallback_question(clusters, patterns, answer_count, turn_count - answer_count)
        except PipelineError:
            question = _fallback_question(clusters, patterns, answer_count, turn_count - answer_count)
    else:
        question = _fallback_question(clusters, patterns, answer_count, turn_count - answer_count)

    question = {
        **question,
        "focus": focus["key"],
        "interview_version": INTERVIEW_VERSION,
    }

    with connection() as db:
        put_setting(db, "current_question", question)
    return {**question, "complete": False, "count": answer_count}


def answer_question(answer: str, skipped_reason: str | None = None) -> dict[str, Any]:
    with connection() as db:
        current = setting(db, "current_question", None)
        if not current:
            raise PipelineError("Ask for a question before submitting an answer.")
        content = answer.strip() or f"[Skipped: {(skipped_reason or 'No reason given').strip()}]"
        cursor = db.execute(
            "INSERT INTO reflections(question, answer, asked_after_stage, target_cluster_id) VALUES (?, ?, ?, ?)",
            (current["question"], content, "stage_5", current.get("target_cluster_id")),
        )
        put_setting(db, "current_question", None)
        turns = db.execute("SELECT COUNT(*) AS count FROM reflections").fetchone()["count"]
        answered = db.execute(
            "SELECT COUNT(*) AS count FROM reflections WHERE answer NOT LIKE '[Skipped:%'"
        ).fetchone()["count"]
        return {
            "id": cursor.lastrowid,
            "count": answered,
            "turns": turns,
            "answered": answered,
            "complete": answered >= INTERVIEW_QUESTION_LIMIT,
        }


def _theme_context() -> tuple[dict[str, Any], set[int], set[int], set[str]]:
    with connection() as db:
        photos = [dict(row) for row in db.execute("SELECT id, path, taken_at, city, annotation_json FROM photos WHERE skipped = 0 AND annotation_json IS NOT NULL").fetchall()]
        reflection_rows = [dict(row) for row in db.execute("SELECT id, question, answer, target_cluster_id FROM reflections").fetchall()]
        patterns = setting(db, "patterns", {})
        clusters = _cluster_context(db)
    reflections = [
        item for item in reflection_rows if not item["answer"].startswith("[Skipped:")
    ]
    supportable_reflection_ids = {item["id"] for item in reflections}
    concrete_terms: set[str] = set()
    photo_summaries = []
    for photo in photos:
        annotation = json_load(photo["annotation_json"], {})
        for item in annotation.get("objects", []):
            concrete_terms.update(re.findall(r"[a-z]{3,}", item.lower()))
        photo_summaries.append({
            "id": photo["id"], "taken_at": photo["taken_at"], "city": photo["city"],
            "annotation": annotation,
        })
    return {
        "photos": photo_summaries,
        "reflections": reflections,
        "clusters": clusters,
        "patterns": patterns,
        "concrete_terms": sorted(concrete_terms),
    }, {item["id"] for item in photos}, supportable_reflection_ids, concrete_terms


def _theme_instruction() -> str:
    return """Generate exactly five distinct *hypotheses*, not conclusions, from the supplied evidence. Return JSON only.

Definition of a theme: a recurring personal value demonstrated through recurring actions or choices, possibly involving meaningful tension, challenge, or incomplete growth, supported by specific memories and photos. Unique means an uncommon combination or interpretation of ordinary experiences, not an extraordinary event.

Hard constraints:
- Never say or imply "your theme is". Use an evidence-bound behavior pattern or unresolved tension, never a trait.
- A statement must contain at least one concrete noun copied from the supplied concrete-terms list. Do not use vague virtue labels.
- Never use these terms in a statement: resilience, perseverance, leadership, passion, dedication, empathy, growth mindset, determination, hard work, overcoming adversity.
- Every theme must have at least three SUPPORTING photo IDs from two different months and one SUPPORTING reflection ID. Add at least one CONTRADICTING evidence item that responsibly limits the claim.
- Skipped interview turns are deliberately absent from this context and must never be invented or cited as evidence.
- At least one hypothesis must be explicitly speculative and set speculative_basis to negative_space or photo_reflection_contradiction. It must actually read the supplied negative-space item or a disagreement between the photos and reflections. All other hypotheses set speculative_basis to none. Be gentle: absence from a roll is not absence from life.
- Do not infer identities, relationships, emotions, values, or private facts from the photos. Other people remain unnamed unless a student has named them in a reflection.
- Do not invent resolution. Incomplete growth is a valid final state.
- commonness_estimate means how often this reading appears in typical college applications (1 rare, 5 very common). Make at most three themes score 4 or 5.
- Scores are only for visible/linked evidence: recurrence, evidence_strength, specificity, distinctiveness. Do not score significance, meaningfulness of growth, or whether the value is the student's own.
- Notes name the visible evidence or the student's reflection, never an identity judgment."""


def _has_banned_statement(statement: str) -> bool:
    lowered = statement.lower()
    return any(term in lowered for term in ABSTRACT_VIRTUES)


def _validate_themes(themes: list[dict[str, Any]], photo_ids: set[int], reflection_ids: set[int], concrete_terms: set[str]) -> list[str]:
    errors = []
    if len(themes) != 5:
        errors.append("Expected exactly five base hypotheses.")
        return errors
    common_count = 0
    has_speculative = False
    with connection() as db:
        photo_dates = {row["id"]: row["taken_at"] for row in db.execute("SELECT id, taken_at FROM photos").fetchall()}
    for index, theme in enumerate(themes, start=1):
        statement = theme.get("statement", "")
        if _has_banned_statement(statement):
            errors.append(f"Theme {index} includes a banned abstract virtue.")
        words = set(re.findall(r"[a-z]{3,}", statement.lower()))
        if concrete_terms and not words.intersection(concrete_terms):
            errors.append(f"Theme {index} lacks a concrete noun from the evidence.")
        if theme.get("commonness_estimate", 0) >= 4:
            common_count += 1
        is_speculative = bool(theme.get("is_speculative"))
        basis = theme.get("speculative_basis")
        has_speculative = has_speculative or (is_speculative and basis in {"negative_space", "photo_reflection_contradiction"})
        if is_speculative != (basis in {"negative_space", "photo_reflection_contradiction"}):
            errors.append(f"Theme {index} has an inconsistent speculative label.")
        supports = [item for item in theme.get("evidence", []) if item.get("kind") == "support"]
        photo_support = {item.get("photo_id") for item in supports if item.get("photo_id") in photo_ids}
        reflection_support = {item.get("reflection_id") for item in supports if item.get("reflection_id") in reflection_ids}
        months = {_month(photo_dates.get(photo_id)) for photo_id in photo_support if _month(photo_dates.get(photo_id))}
        has_contradict = any(item.get("kind") == "contradict" for item in theme.get("evidence", []))
        if len(photo_support) < MIN_THEME_PHOTOS or len(months) < 2 or not reflection_support:
            errors.append(f"Theme {index} does not meet its required evidence density.")
        if not has_contradict:
            errors.append(f"Theme {index} has no contradicting evidence.")
    if common_count > 3:
        errors.append("More than three common readings require second-pass alternatives.")
    if not has_speculative:
        errors.append("At least one theme must be marked speculative.")
    return errors


def _alternative_instruction() -> str:
    return """For each supplied common reading, offer one less-common interpretation of exactly the same linked evidence. Return JSON only. It must be another hypothesis, not a conclusion. Each statement must retain a concrete noun from the evidence; do not use abstract virtue labels (including resilience, perseverance, leadership, passion, dedication, empathy, growth mindset, determination, hard work, or overcoming adversity). Do not create a redemption arc, infer identity, or resolve an unanswered tension. Set commonness_estimate between 1 and 3."""


def _insert_theme(db: Any, theme: dict[str, Any], alternative_to: int | None = None) -> int:
    scores = dict(theme["model_scores"])
    if alternative_to is not None:
        scores["alternative_to"] = alternative_to
    cursor = db.execute(
        """INSERT INTO themes(statement, tension, confidence, commonness_estimate, model_scores_json, is_speculative)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (theme["statement"], theme.get("tension"), theme["confidence"], theme["commonness_estimate"], json.dumps(scores), int(bool(theme.get("is_speculative", False)))),
    )
    theme_id = cursor.lastrowid
    for item in theme.get("evidence", []):
        db.execute(
            "INSERT INTO evidence(theme_id, photo_id, reflection_id, kind, note) VALUES (?, ?, ?, ?, ?)",
            (theme_id, item.get("photo_id"), item.get("reflection_id"), item["kind"], item["note"]),
        )
    db.execute("INSERT INTO weightings(theme_id) VALUES (?)", (theme_id,))
    return int(theme_id)


def generate_themes() -> dict[str, Any]:
    context, photo_ids, reflection_ids, concrete_terms = _theme_context()
    if len(photo_ids) < MIN_THEME_PHOTOS:
        raise PipelineError("Theme hypotheses need at least three annotated photos.")
    if len(reflection_ids) < INTERVIEW_QUESTION_LIMIT:
        remaining = INTERVIEW_QUESTION_LIMIT - len(reflection_ids)
        raise PipelineError(
            f"Answer {remaining} more scene question{'' if remaining == 1 else 's'} before generating possible readings. Skipped questions are replaced and never used as evidence."
        )
    source = json.dumps(context, ensure_ascii=False)
    model = claude_model()
    attempts: list[str] = []
    themes: list[dict[str, Any]] | None = None
    for attempt in range(2):
        extra = "" if not attempts else "\nRepair the following failures while keeping the output grounded: " + "; ".join(attempts)
        output = _model_json(
            "generate_theme_hypotheses", model, _theme_instruction() + extra,
            [{"type": "input_text", "text": source}], "theme_hypotheses", THEME_SCHEMA,
        )
        candidate = output["themes"]
        attempts = _validate_themes(candidate, photo_ids, reflection_ids, concrete_terms)
        if not attempts:
            themes = candidate
            break
    if themes is None:
        raise PipelineError("The model could not produce evidence-dense hypotheses yet. Add more reflections or rerun after reviewing annotations.")

    common_indexes = [index for index, theme in enumerate(themes) if theme["commonness_estimate"] >= 4]
    alternatives: list[dict[str, Any]] = []
    if common_indexes:
        alternative_source = json.dumps(
            {"common_readings": [{"source_index": index, **themes[index]} for index in common_indexes], "concrete_terms": context["concrete_terms"]},
            ensure_ascii=False,
        )
        alternative_output = _model_json(
            "generate_less_common_readings", model, _alternative_instruction(),
            [{"type": "input_text", "text": alternative_source}], "theme_alternatives", ALTERNATIVE_SCHEMA,
        )
        alternatives = alternative_output["alternatives"]
        expected = set(common_indexes)
        present = {item["source_index"] for item in alternatives}
        if expected != present or len(themes) + len(alternatives) > 8:
            raise PipelineError("The required less-common alternatives could not be generated within the five-to-eight hypothesis limit. Please try again.")
        for alternative in alternatives:
            if _has_banned_statement(alternative["statement"]):
                raise PipelineError("A less-common alternative used an abstract virtue; please try again.")
            words = set(re.findall(r"[a-z]{3,}", alternative["statement"].lower()))
            if concrete_terms and not words.intersection(concrete_terms):
                raise PipelineError("A less-common alternative was not concrete enough; please try again.")

    with connection() as db:
        db.execute("DELETE FROM themes")
        inserted_ids = [_insert_theme(db, theme) for theme in themes]
        for alternative in alternatives:
            source_theme = themes[alternative["source_index"]]
            alternative_with_evidence = {**alternative, "is_speculative": source_theme.get("is_speculative", False), "evidence": source_theme["evidence"]}
            _insert_theme(db, alternative_with_evidence, alternative_to=inserted_ids[alternative["source_index"]])
        put_setting(db, "last_theme_generation", {"at": now(), "count": len(themes) + len(alternatives)})
    return {"count": len(themes) + len(alternatives), "alternatives": len(alternatives)}


def update_weighting(theme_id: int, significance: int, growth_meaningful: int, is_mine: bool) -> None:
    if not all(1 <= value <= 5 for value in (significance, growth_meaningful)):
        raise PipelineError("Sliders must stay between 1 and 5.")
    with connection() as db:
        result = db.execute(
            "UPDATE weightings SET significance = ?, growth_meaningful = ?, is_mine = ? WHERE theme_id = ?",
            (significance, growth_meaningful, int(is_mine), theme_id),
        )
        if not result.rowcount:
            raise PipelineError("That hypothesis no longer exists.")


def themes_with_evidence() -> list[dict[str, Any]]:
    with connection() as db:
        themes = [dict(row) for row in db.execute(
            """SELECT t.*, w.significance, w.growth_meaningful, w.is_mine
               FROM themes t JOIN weightings w ON w.theme_id = t.id ORDER BY t.id"""
        ).fetchall()]
        for theme in themes:
            theme["model_scores"] = json_load(theme.pop("model_scores_json"), {})
            theme["is_speculative"] = bool(theme["is_speculative"])
            theme["is_mine"] = bool(theme["is_mine"])
            rows = db.execute(
                """SELECT e.id, e.kind, e.note, p.id AS photo_id, p.taken_at, p.path, r.id AS reflection_id, r.question, r.answer
                   FROM evidence e LEFT JOIN photos p ON p.id = e.photo_id
                   LEFT JOIN reflections r ON r.id = e.reflection_id WHERE e.theme_id = ? ORDER BY e.kind, e.id""",
                (theme["id"],),
            ).fetchall()
            theme["evidence"] = [dict(row) for row in rows]
    return themes


def summary() -> dict[str, Any]:
    with connection() as db:
        photo_counts = db.execute(
            "SELECT COUNT(*) AS total, SUM(CASE WHEN annotation_json IS NOT NULL THEN 1 ELSE 0 END) AS annotated, SUM(skipped) AS skipped FROM photos"
        ).fetchone()
        date_range = db.execute("SELECT MIN(taken_at) AS start, MAX(taken_at) AS end FROM photos WHERE taken_at IS NOT NULL").fetchone()
        cluster_counts = {row["kind"]: row["count"] for row in db.execute("SELECT kind, COUNT(*) AS count FROM clusters GROUP BY kind").fetchall()}
        reflection_counts = db.execute(
            """SELECT COUNT(*) AS turns,
                      SUM(CASE WHEN answer NOT LIKE '[Skipped:%' THEN 1 ELSE 0 END) AS answered
               FROM reflections"""
        ).fetchone()
        interview_turns = reflection_counts["turns"]
        answered_reflections = reflection_counts["answered"] or 0
        return {
            "photos": {"total": photo_counts["total"], "annotated": photo_counts["annotated"] or 0, "skipped": photo_counts["skipped"] or 0},
            "date_range": {"start": date_range["start"], "end": date_range["end"]},
            "clusters": cluster_counts,
            "reflections": interview_turns,
            "interview": {
                "turns": interview_turns,
                "answered": answered_reflections,
                "skipped": interview_turns - answered_reflections,
                "target": INTERVIEW_QUESTION_LIMIT,
                "complete": interview_turns >= INTERVIEW_QUESTION_LIMIT,
            },
            "themes": db.execute("SELECT COUNT(*) AS count FROM themes").fetchone()["count"],
            "location_permission": bool(setting(db, "location_permission", False)),
            "ingest_source": setting(db, "last_ingest", {}).get("source_mode"),
            "skim": setting(db, "skim_briefing", None),
            "patterns": setting(db, "patterns", {}),
            "activities": setting(db, "activity_list", []),
        }


def list_clusters() -> list[dict[str, Any]]:
    with connection() as db:
        clusters = _cluster_context(db)
        for cluster in clusters:
            cluster["details"] = json_load(db.execute("SELECT details_json FROM clusters WHERE id = ?", (cluster["id"],)).fetchone()["details_json"], {})
    return clusters


def image_blob(photo_id: int, thumbnail: bool = True) -> bytes | None:
    column = "thumb_blob" if thumbnail else "source_blob"
    with connection() as db:
        row = db.execute(f"SELECT {column} AS image FROM photos WHERE id = ?", (photo_id,)).fetchone()
        return row["image"] if row else None


def read_audit() -> str:
    if not AUDIT_PATH.exists():
        return "No outbound API calls have been recorded yet."
    return AUDIT_PATH.read_text(encoding="utf-8")


def export_markdown(theme_id: int) -> str:
    themes = {theme["id"]: theme for theme in themes_with_evidence()}
    theme = themes.get(theme_id)
    if not theme:
        raise PipelineError("That hypothesis no longer exists.")
    lines = [
        "# Evidence map",
        "",
        "## One reading of your evidence is",
        "",
        theme["statement"],
        "",
        f"**Confidence:** {theme['confidence']}  ",
        f"**Tension:** {theme.get('tension') or 'Not stated'}  ",
        f"**Commonness estimate:** {theme['commonness_estimate']}/5",
        "",
        "This is a hypothesis to test, not a verdict about your identity.",
        "",
        "## Supporting evidence",
        "",
    ]
    for item in theme["evidence"]:
        if item["kind"] != "support":
            continue
        if item["photo_id"]:
            lines.append(f"- Photo #{item['photo_id']} ({item['taken_at'] or 'date unavailable'}): {item['note']}")
        else:
            lines.append(f"- Reflection #{item['reflection_id']}: {item['note']}\n  - Question: {item['question']}\n  - Answer: {item['answer']}")
    lines.extend(["", "## Evidence that complicates this reading", ""])
    for item in theme["evidence"]:
        if item["kind"] != "contradict":
            continue
        source = f"Photo #{item['photo_id']}" if item["photo_id"] else f"Reflection #{item['reflection_id']}"
        lines.append(f"- {source}: {item['note']}")
    lines.extend([
        "", "## Questions to carry into writing", "",
        f"- What is one scene around the {next((item['photo_id'] for item in theme['evidence'] if item['photo_id']), 'linked photo')} that makes this reading feel true, and what does it leave unresolved?",
        f"- Where does the tension in \"{theme.get('tension') or theme['statement']}\" show up in a specific choice you made?",
        "- Which detail would a reader need to see to understand this as more than a familiar application story?",
    ])
    return "\n".join(lines) + "\n"


def wipe_all() -> None:
    from .config import DB_PATH

    # Original photo folders are intentionally untouched; only the app's local working data is removed.
    if DB_PATH.exists():
        DB_PATH.unlink()
    if AUDIT_PATH.exists():
        AUDIT_PATH.unlink()
    from .database import init_db

    init_db()
