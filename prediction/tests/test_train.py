import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd


PREDICTION_DIR = Path(__file__).resolve().parents[1]
if str(PREDICTION_DIR) not in sys.path:
    sys.path.insert(0, str(PREDICTION_DIR))

import train


class PromotionGateTests(unittest.TestCase):
    def test_candidate_must_meet_baseline_improvement_margin(self):
        promoted, reason = train.promotion_gate(
            candidate_mae=99.5,
            baseline_mae=100,
            current_model_mae=None,
            min_baseline_improvement=0.01,
            current_model_tolerance=0.01,
        )

        self.assertFalse(promoted)
        self.assertIn("below the required 1.00%", reason)

    def test_candidate_must_not_regress_beyond_current_tolerance(self):
        promoted, reason = train.promotion_gate(
            candidate_mae=102,
            baseline_mae=150,
            current_model_mae=100,
            min_baseline_improvement=0.01,
            current_model_tolerance=0.01,
        )

        self.assertFalse(promoted)
        self.assertIn("beyond the allowed 1.00%", reason)

    def test_candidate_passes_both_gates(self):
        promoted, reason = train.promotion_gate(
            candidate_mae=98.5,
            baseline_mae=100,
            current_model_mae=99,
            min_baseline_improvement=0.01,
            current_model_tolerance=0.01,
        )

        self.assertTrue(promoted)
        self.assertIn("passed", reason)

    def test_first_model_has_no_incumbent_gate(self):
        promoted, _ = train.promotion_gate(
            candidate_mae=98,
            baseline_mae=100,
            current_model_mae=None,
            min_baseline_improvement=0.01,
            current_model_tolerance=0.01,
        )

        self.assertTrue(promoted)

    def test_zero_mae_baseline_rejects_relative_improvement_gate(self):
        promoted, reason = train.promotion_gate(
            candidate_mae=0,
            baseline_mae=0,
            current_model_mae=None,
            min_baseline_improvement=0.01,
            current_model_tolerance=0.01,
        )

        self.assertFalse(promoted)
        self.assertIn("relative improvement cannot be demonstrated", reason)

    def test_zero_mae_incumbent_rejects_nonzero_candidate_without_division(self):
        promoted, reason = train.promotion_gate(
            candidate_mae=0.1,
            baseline_mae=100,
            current_model_mae=0,
            min_baseline_improvement=0.01,
            current_model_tolerance=0.01,
        )

        self.assertFalse(promoted)
        self.assertIn("active model MAE is zero", reason)


class BatchIdempotencyTests(unittest.TestCase):
    def test_completed_batch_is_skipped_before_loading_training_data(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            model_dir = Path(temporary_dir)
            (model_dir / "last_training.json").write_text(
                '{"raw_batch_id":"batch-1","status":"promoted"}\n',
                encoding="utf-8",
            )
            with (
                patch.object(
                    train,
                    "_latest_successful_raw_batch_id",
                    return_value="batch-1",
                ),
                patch.object(train, "build_training_frame") as build_frame,
            ):
                result = train.train_and_promote(
                    object(),
                    model_dir=model_dir,
                )

        self.assertTrue(result["skipped"])
        self.assertEqual(result["raw_batch_id"], "batch-1")
        build_frame.assert_not_called()

    def test_force_retrain_bypasses_completed_batch_marker(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            model_dir = Path(temporary_dir)
            (model_dir / "last_training.json").write_text(
                '{"raw_batch_id":"batch-1","status":"promoted"}\n',
                encoding="utf-8",
            )
            with (
                patch.object(
                    train,
                    "_latest_successful_raw_batch_id",
                    return_value="batch-1",
                ),
                patch.object(
                    train,
                    "build_training_frame",
                    side_effect=RuntimeError("force path reached"),
                ) as build_frame,
            ):
                with self.assertRaisesRegex(RuntimeError, "force path reached"):
                    train.train_and_promote(
                        object(),
                        model_dir=model_dir,
                        force_retrain=True,
                    )

        build_frame.assert_called_once()

    def test_new_batch_reaches_training_with_or_without_force(self):
        for force_retrain in (False, True):
            with self.subTest(force_retrain=force_retrain):
                with tempfile.TemporaryDirectory() as temporary_dir:
                    model_dir = Path(temporary_dir)
                    (model_dir / "last_training.json").write_text(
                        '{"raw_batch_id":"batch-1","status":"promoted"}\n',
                        encoding="utf-8",
                    )
                    with (
                        patch.object(
                            train,
                            "_latest_successful_raw_batch_id",
                            return_value="batch-2",
                        ),
                        patch.object(
                            train,
                            "build_training_frame",
                            side_effect=RuntimeError(
                                "new batch training reached",
                            ),
                        ) as build_frame,
                    ):
                        with self.assertRaisesRegex(
                            RuntimeError,
                            "new batch training reached",
                        ):
                            train.train_and_promote(
                                object(),
                                model_dir=model_dir,
                                force_retrain=force_retrain,
                            )

                    build_frame.assert_called_once()

    def test_kestra_switch_expression_matches_eight_case_matrix(self):
        flow_path = Path(__file__).resolve().parents[2] / "flows" / "caiso_pipeline.yaml"
        flow_text = flow_path.read_text(encoding="utf-8")
        match = re.search(
            r'^\s+runIf:\s*"\{\{\s*(.*?)\s*\}\}"\s*$',
            flow_text,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(match, "train_model must have a Kestra runIf")
        expression = match.group(1)
        self.assertEqual(
            expression,
            "inputs.train_model or inputs.force_retrain",
        )

        same_batch = {
            (False, False): "no train",
            (True, False): "skip",
            (True, True): "train",
            (False, True): "train",
        }
        new_batch = {
            (False, False): "no train",
            (True, False): "train",
            (True, True): "train",
            (False, True): "train",
        }
        for already_trained, cases in (
            (True, same_batch),
            (False, new_batch),
        ):
            for (train_model, force_retrain), expected in cases.items():
                with self.subTest(
                    already_trained=already_trained,
                    train_model=train_model,
                    force_retrain=force_retrain,
                ):
                    run_task = train_model or force_retrain
                    if not run_task:
                        actual = "no train"
                    elif already_trained and not force_retrain:
                        actual = "skip"
                    else:
                        actual = "train"
                    self.assertEqual(actual, expected)

    def test_active_model_metadata_recovers_missing_training_marker(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            model_dir = Path(temporary_dir)
            pointer = {
                "model_file": "model_active.joblib",
                "metadata_file": "model_active.json",
            }
            (model_dir / "current.json").write_text(
                json.dumps(pointer),
                encoding="utf-8",
            )
            (model_dir / "model_active.json").write_text(
                '{"raw_batch_id":"batch-1"}',
                encoding="utf-8",
            )

            with patch.object(
                train,
                "_latest_successful_raw_batch_id",
                return_value="batch-1",
            ), patch.object(train, "build_training_frame") as build_frame:
                result = train.train_and_promote(
                    object(),
                    model_dir=model_dir,
                )

        self.assertTrue(result["skipped"])
        build_frame.assert_not_called()


class AtomicWriteTests(unittest.TestCase):
    def test_json_write_is_atomic_and_preserves_old_file_on_replace_error(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            destination = Path(temporary_dir) / "current.json"
            train.atomic_write_json(destination, {"model_file": "old.joblib"})
            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                '{\n  "model_file": "old.joblib"\n}\n',
            )

            with patch.object(
                train.os,
                "replace",
                side_effect=OSError("simulated rename failure"),
            ):
                with self.assertRaisesRegex(OSError, "simulated rename failure"):
                    train.atomic_write_json(
                        destination,
                        {"model_file": "new.joblib"},
                    )

            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                '{\n  "model_file": "old.joblib"\n}\n',
            )
            self.assertEqual(list(Path(temporary_dir).glob(".*.tmp")), [])

    def test_rejected_candidate_does_not_change_current_pointer(self):
        timestamps = pd.date_range("2023-12-25", periods=14 * 24, freq="h")
        hours = timestamps.hour.to_numpy()
        days = timestamps.dayofweek.to_numpy()
        rows = {
            "hour": hours,
            "day_of_week": days,
            "month": timestamps.month.to_numpy(),
            "is_holiday": np.zeros(len(timestamps), dtype="int8"),
            "is_dst_transition_day": np.zeros(len(timestamps), dtype="int8"),
            "temp_pop_wt_c": 15 + np.sin(hours / 24 * 2 * np.pi) * 5,
            "shortwave_radiation_pop_wt_wm2": np.maximum(
                0,
                300 * np.sin((hours - 6) / 12 * np.pi),
            ),
            "cloud_cover_pop_wt_pct": np.full(len(timestamps), 30.0),
            "temp_c_los_angeles": np.full(len(timestamps), 18.0),
            "temp_c_riverside": np.full(len(timestamps), 20.0),
            "temp_c_san_diego": np.full(len(timestamps), 17.0),
            "temp_c_san_francisco": np.full(len(timestamps), 14.0),
            "temp_c_san_jose": np.full(len(timestamps), 16.0),
            "temp_c_sacramento": np.full(len(timestamps), 19.0),
            "temp_c_fresno": np.full(len(timestamps), 22.0),
            "demand_mwh": (
                20_000
                + hours * 150
                + days * 30
                + np.sin(np.arange(len(timestamps))) * 25
            ),
            "datetime_local": timestamps,
            "demand_is_imputed": pd.array(
                np.zeros(len(timestamps), dtype=bool),
                dtype="boolean",
            ),
        }
        frame = pd.DataFrame(rows)

        with tempfile.TemporaryDirectory() as temporary_dir:
            model_dir = Path(temporary_dir)
            pointer = model_dir / "current.json"
            original_pointer = (
                '{"model_file":"model_active.joblib",'
                '"metadata_file":"model_active.json"}\n'
            )
            pointer.write_text(original_pointer, encoding="utf-8")
            (model_dir / "model_active.json").write_text(
                '{"feature_list":[]}',
                encoding="utf-8",
            )

            with (
                patch.object(train, "build_training_frame", return_value=frame),
                patch.object(
                    train,
                    "_latest_successful_raw_batch_id",
                    return_value="batch-1",
                ),
                patch.object(
                    train,
                    "_load_current_model",
                    return_value=(None, "active.joblib"),
                ),
                patch.object(
                    train,
                    "promotion_gate",
                    return_value=(False, "test rejection"),
                ),
            ):
                with self.assertRaisesRegex(
                    train.PromotionRejected,
                    "test rejection",
                ):
                    train.train_and_promote(
                        object(),
                        model_dir=model_dir,
                        keep_versions=2,
                    )

            self.assertEqual(
                pointer.read_text(encoding="utf-8"),
                original_pointer,
            )
            self.assertEqual(len(list(model_dir.glob("model_*.joblib"))), 1)
            self.assertEqual(
                len(
                    [
                        path
                        for path in model_dir.glob("model_*.json")
                        if path.name != "model_active.json"
                    ]
                ),
                1,
            )
            marker = json.loads(
                (model_dir / "last_training.json").read_text(
                    encoding="utf-8",
                )
            )
            self.assertEqual(marker["raw_batch_id"], "batch-1")
            self.assertEqual(marker["status"], "promotion_rejected")


if __name__ == "__main__":
    unittest.main()
