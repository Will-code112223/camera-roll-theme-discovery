from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app import config, database, pipeline


ANNOTATION = {
    "setting": "a desk",
    "activity": "an object is resting on the surface",
    "objects": ["notebook"],
    "people_count": 0,
    "is_of_a_person_alone": False,
    "mood_signals": ["soft side lighting"],
    "photo_intent": "documentation",
}


class RuntimeConfigurationTests(unittest.TestCase):
    def test_env_edits_are_visible_without_reimporting(self) -> None:
        original_root = config.ROOT
        with tempfile.TemporaryDirectory() as temporary_dir:
            config.ROOT = Path(temporary_dir)
            env_path = config.ROOT / ".env"
            env_path.write_text("ANTHROPIC_API_KEY=first-key\nANTHROPIC_MODEL=first-model\n", encoding="utf-8")
            self.assertEqual(config.anthropic_api_key(), "first-key")
            self.assertEqual(config.claude_model(), "first-model")

            env_path.write_text("ANTHROPIC_API_KEY=second-key\nANTHROPIC_MODEL=second-model\n", encoding="utf-8")
            self.assertEqual(config.anthropic_api_key(), "second-key")
            self.assertEqual(config.claude_model(), "second-model")
        config.ROOT = original_root


class ModelFailureTests(unittest.TestCase):
    def test_schema_is_normalized_for_anthropic_structured_outputs(self) -> None:
        normalized = pipeline._anthropic_schema(
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "count": {"type": "integer", "minimum": 0},
                    "items": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
                },
                "required": ["count", "items"],
            }
        )
        self.assertNotIn("minimum", normalized["properties"]["count"])
        self.assertNotIn("maxItems", normalized["properties"]["items"])
        self.assertFalse(normalized["additionalProperties"])

    def test_all_text_generation_schemas_support_nullable_ids(self) -> None:
        for schema in (pipeline.QUESTION_SCHEMA, pipeline.THEME_SCHEMA, pipeline.ALTERNATIVE_SCHEMA):
            normalized = pipeline._anthropic_schema(schema)
            self.assertEqual(normalized["type"], "object")

    def test_missing_key_is_audited_without_prompt_contents(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            audit_path = Path(temporary_dir) / "audit.jsonl"
            with (
                patch.object(pipeline, "AUDIT_PATH", audit_path),
                patch.object(pipeline, "anthropic_api_key", return_value=None),
            ):
                with self.assertRaisesRegex(pipeline.PipelineError, "ANTHROPIC_API_KEY"):
                    pipeline._model_json(
                        "annotate_photo",
                        "test-model",
                        "private prompt contents",
                        [{"type": "input_text", "text": "private image context"}],
                        "test_schema",
                        {"type": "object"},
                        item_count=1,
                    )

            entry = json.loads(audit_path.read_text(encoding="utf-8"))
            self.assertEqual(entry["status"], "failed")
            self.assertEqual(entry["error_type"], "PipelineError")
            serialized = json.dumps(entry)
            self.assertNotIn("private prompt contents", serialized)
            self.assertNotIn("private image context", serialized)


class AnnotationBatchTests(unittest.TestCase):
    def _temporary_database(self, directory: str) -> Path:
        path = Path(directory) / "test.db"
        with patch.object(database, "DB_PATH", path):
            database.init_db()
            with database.connection() as db:
                db.executemany(
                    "INSERT INTO photos(path, source_blob, skipped) VALUES (?, ?, 0)",
                    [("one.jpg", b"one"), ("two.jpg", b"two"), ("three.jpg", b"three")],
                )
        return path

    def test_batch_stops_after_first_model_failure_and_keeps_success(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            db_path = self._temporary_database(temporary_dir)
            calls = [ANNOTATION, pipeline.PipelineError("Anthropic rejected the API key.")]
            with (
                patch.object(database, "DB_PATH", db_path),
                patch.object(pipeline, "claude_model", return_value="test-model"),
                patch.object(pipeline, "_model_json", side_effect=calls) as model_call,
            ):
                result = pipeline.annotate_pending(3)
                with database.connection() as db:
                    saved = db.execute("SELECT annotation_json FROM photos ORDER BY id").fetchall()

            self.assertEqual(model_call.call_count, 2)
            self.assertEqual(result["annotated"], 1)
            self.assertEqual(result["failed"], 1)
            self.assertEqual(result["remaining"], 2)
            self.assertIsNotNone(saved[0]["annotation_json"])
            self.assertIsNone(saved[1]["annotation_json"])
            self.assertIsNone(saved[2]["annotation_json"])

    def test_zero_successes_returns_the_real_model_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            db_path = self._temporary_database(temporary_dir)
            with (
                patch.object(database, "DB_PATH", db_path),
                patch.object(pipeline, "claude_model", return_value="test-model"),
                patch.object(pipeline, "_model_json", side_effect=pipeline.PipelineError("The configured model is unavailable.")) as model_call,
            ):
                with self.assertRaisesRegex(pipeline.PipelineError, "configured model"):
                    pipeline.annotate_pending(3)
            self.assertEqual(model_call.call_count, 1)


if __name__ == "__main__":
    unittest.main()
