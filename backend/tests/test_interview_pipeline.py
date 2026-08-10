from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app import database, pipeline


ANNOTATION = {
    "setting": "a kitchen table",
    "activity": "writing in a notebook",
    "objects": ["notebook", "pencil"],
    "people_count": 0,
    "is_of_a_person_alone": False,
    "mood_signals": ["window light"],
    "photo_intent": "documentation",
}


class InterviewPipelineTests(unittest.TestCase):
    def _initialize(self, path: Path, reflection_count: int = 0) -> None:
        database.init_db()
        with database.connection() as db:
            for index, taken_at in enumerate(("2025-01-02T12:00:00", "2025-02-03T12:00:00", "2025-03-04T12:00:00"), start=1):
                db.execute(
                    "INSERT INTO photos(path, taken_at, annotation_json, skipped) VALUES (?, ?, ?, 0)",
                    (f"photo-{index}.jpg", taken_at, json.dumps(ANNOTATION)),
                )
            cluster_id = db.execute(
                "INSERT INTO clusters(kind, label, start_at, end_at) VALUES ('subject', 'notebook at the kitchen table', '2025-01-02', '2025-03-04')"
            ).lastrowid
            db.executemany(
                "INSERT INTO photo_clusters(photo_id, cluster_id) VALUES (?, ?)",
                [(1, cluster_id), (2, cluster_id), (3, cluster_id)],
            )
            database.put_setting(
                db,
                "patterns",
                {
                    "negative_space": [
                        {
                            "kind": "roll_gap",
                            "days": 101,
                            "start": "2025-03-05",
                            "end": "2025-06-14",
                        }
                    ]
                },
            )
            for index in range(reflection_count):
                db.execute(
                    "INSERT INTO reflections(question, answer, asked_after_stage) VALUES (?, ?, 'stage_5')",
                    (f"Scene question {index + 1}?", f"Specific scene answer {index + 1}"),
                )

    def test_five_fallback_questions_use_five_distinct_scene_lenses(self) -> None:
        cluster = {
            "id": 1,
            "label": "kitchen notebooks",
            "photo_count": 3,
            "start_at": "2025-01-02",
            "end_at": "2025-03-04",
            "sample_photos": [{"annotation": ANNOTATION}],
        }
        patterns = {
            "negative_space": [
                {"kind": "roll_gap", "days": 101, "start": "2025-03-05", "end": "2025-06-14"}
            ]
        }
        questions = [pipeline._fallback_question([cluster], patterns, number)["question"] for number in range(5)]
        self.assertEqual(len(set(questions)), 5)
        self.assertIn("before", questions[0])
        self.assertIn("detail", questions[1])
        self.assertIn("expect", questions[2])
        self.assertIn("early", questions[3])
        self.assertIn("unresolved", questions[4])

    def test_interview_stops_after_five_answers_and_replaces_legacy_question(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            db_path = Path(temporary_dir) / "test.db"
            with (
                patch.object(database, "DB_PATH", db_path),
                patch.object(pipeline, "anthropic_api_key", return_value=None),
            ):
                self._initialize(db_path)
                with database.connection() as db:
                    database.put_setting(
                        db,
                        "current_question",
                        {"question": "Old repetitive question?", "target_cluster_id": 1},
                    )

                questions = []
                for index in range(5):
                    question = pipeline.next_question()
                    self.assertFalse(question["complete"])
                    self.assertEqual(question["count"], index)
                    self.assertNotEqual(question["question"], "Old repetitive question?")
                    questions.append(question["question"])
                    result = pipeline.answer_question(f"A specific scene answer {index + 1}")
                    self.assertEqual(result["count"], index + 1)

                self.assertEqual(len(set(questions)), 5)
                self.assertEqual(pipeline.next_question(), {"complete": True, "count": 5, "turns": 5})

    def test_skip_gets_a_different_replacement_and_does_not_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            db_path = Path(temporary_dir) / "test.db"
            with (
                patch.object(database, "DB_PATH", db_path),
                patch.object(pipeline, "anthropic_api_key", return_value=None),
            ):
                self._initialize(db_path)
                first = pipeline.next_question()
                skipped = pipeline.answer_question("", "I do not remember this one")
                replacement = pipeline.next_question()
                status = pipeline.summary()["interview"]

            self.assertEqual(skipped["count"], 0)
            self.assertFalse(skipped["complete"])
            self.assertNotEqual(first["question"], replacement["question"])
            self.assertEqual(status["answered"], 0)
            self.assertEqual(status["skipped"], 1)
            self.assertFalse(status["complete"])

    def test_theme_generation_is_blocked_before_five_answers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            db_path = Path(temporary_dir) / "test.db"
            with patch.object(database, "DB_PATH", db_path):
                self._initialize(db_path, reflection_count=4)
                with patch.object(pipeline, "_model_json") as model_call:
                    with self.assertRaisesRegex(pipeline.PipelineError, "Answer 1 more scene question"):
                        pipeline.generate_themes()
                model_call.assert_not_called()

    def test_five_answers_reach_and_complete_theme_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            db_path = Path(temporary_dir) / "test.db"
            with patch.object(database, "DB_PATH", db_path):
                self._initialize(db_path, reflection_count=5)
                statements = (
                    "The notebook records beginnings but leaves the finished page outside the frame.",
                    "A notebook returns to the kitchen table even when the surrounding activity changes.",
                    "The pencil and notebook preserve attempts more often than completed work.",
                    "Across months, the notebook shifts places while the act of recording persists.",
                    "The missing notebook photos complicate the repeated kitchen-table scenes.",
                )
                themes = []
                for index, statement in enumerate(statements):
                    themes.append(
                        {
                            "statement": statement,
                            "tension": "The visible pattern stays incomplete.",
                            "confidence": "medium",
                            "commonness_estimate": 2,
                            "is_speculative": index == 4,
                            "speculative_basis": "negative_space" if index == 4 else "none",
                            "model_scores": {
                                "recurrence": 4,
                                "evidence_strength": 4,
                                "specificity": 4,
                                "distinctiveness": 3,
                            },
                            "evidence": [
                                {"photo_id": 1, "reflection_id": None, "kind": "support", "note": "January notebook scene."},
                                {"photo_id": 2, "reflection_id": None, "kind": "support", "note": "February notebook scene."},
                                {"photo_id": 3, "reflection_id": None, "kind": "support", "note": "March notebook scene."},
                                {"photo_id": None, "reflection_id": 1, "kind": "support", "note": "The student reconstructed the scene."},
                                {"photo_id": 1, "reflection_id": None, "kind": "contradict", "note": "One image does not show the same action."},
                            ],
                        }
                    )

                with (
                    patch.object(pipeline, "claude_model", return_value="test-model"),
                    patch.object(pipeline, "_model_json", return_value={"themes": themes}) as model_call,
                ):
                    result = pipeline.generate_themes()

                self.assertEqual(result, {"count": 5, "alternatives": 0})
                self.assertEqual(model_call.call_count, 1)
                with database.connection() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM themes").fetchone()[0], 5)


if __name__ == "__main__":
    unittest.main()
