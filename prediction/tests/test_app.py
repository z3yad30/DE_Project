import json
import os
import tempfile
import unittest
from pathlib import Path

import joblib
import numpy as np
from sklearn.dummy import DummyRegressor
from streamlit.testing.v1 import AppTest

from prediction.features import FEATURES


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


class StreamlitAppSmokeTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.model_dir = Path(self.temporary_directory.name)
        self.previous_model_dir = os.environ.get("MODEL_DIR")
        os.environ["MODEL_DIR"] = str(self.model_dir)

    def tearDown(self):
        if self.previous_model_dir is None:
            os.environ.pop("MODEL_DIR", None)
        else:
            os.environ["MODEL_DIR"] = self.previous_model_dir
        self.temporary_directory.cleanup()

    def _write_tiny_model(
        self,
        *,
        version="smoke-test-v1",
        constant=12345.0,
    ):
        model_name = "model_smoke.joblib"
        metadata_name = "model_smoke.json"
        model = DummyRegressor(strategy="constant", constant=constant)
        model.fit(np.zeros((1, len(FEATURES))), [constant])
        joblib.dump(model, self.model_dir / model_name)
        (self.model_dir / metadata_name).write_text(
            json.dumps(
                {
                    "created_at_utc": version,
                    "feature_list": FEATURES,
                    "train": {
                        "start_local": "2020-01-01 00:00:00",
                        "end_local": "2023-12-31 23:00:00",
                        "rows": 1,
                    },
                    "metrics": {
                        "candidate": {
                            "overall": {
                                "mae_mwh": 1.0,
                                "mape_pct": 0.01,
                                "r2": 0.99,
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        (self.model_dir / "current.json").write_text(
            json.dumps(
                {
                    "model_file": model_name,
                    "metadata_file": metadata_name,
                    "promoted_at_utc": version,
                }
            ),
            encoding="utf-8",
        )

    def test_missing_model_shows_guidance_without_streamlit_exception(self):
        app = AppTest.from_file(str(APP_PATH)).run()

        self.assertEqual(len(app.exception), 0)
        self.assertTrue(
            any("No active model is available" in item.value for item in app.warning)
        )

    def test_real_raw_sample_defaults_predict_with_tiny_model(self):
        self._write_tiny_model()
        app = AppTest.from_file(str(APP_PATH)).run()

        self.assertEqual(len(app.exception), 0)
        self.assertTrue(
            any("smoke-test-v1" in item.value for item in app.caption)
        )
        app.button[0].click().run()

        self.assertEqual(len(app.exception), 0)
        self.assertTrue(
            any("12,345.00 MWh" in item.value for item in app.metric)
        )

    def test_model_reloads_when_current_pointer_changes(self):
        self._write_tiny_model()
        app = AppTest.from_file(str(APP_PATH)).run()
        self._write_tiny_model(version="smoke-test-v2", constant=54321.0)

        app.run()

        self.assertEqual(len(app.exception), 0)
        self.assertTrue(
            any("smoke-test-v2" in item.value for item in app.caption)
        )
        app.button[0].click().run()
        self.assertTrue(
            any("54,321.00 MWh" in item.value for item in app.metric)
        )


if __name__ == "__main__":
    unittest.main()
