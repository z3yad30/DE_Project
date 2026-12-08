import os
import unittest
from pathlib import Path

import pandas as pd

from prediction.features import (
    FEATURES,
    REQUIRED_RAW_COLUMNS,
    build_training_frame,
    transform_raw,
    validate_raw,
)
from scripts.cleaning_utils import parse_local_wall_time


ROOT = Path(__file__).resolve().parents[2]
RAW_COLUMNS_SQL = """
    raw.datetime_local,
    raw.hour,
    raw.day_of_week,
    raw.month,
    raw.is_holiday_statutory,
    raw.is_holiday_observed,
    raw.is_holiday_ca_statutory,
    raw.is_holiday_ca_observed,
    raw.is_dst_transition_day,
    raw.temp_pop_wt_c,
    raw.shortwave_radiation_pop_wt_wm2,
    raw.cloud_cover_pop_wt_pct,
    raw.temp_c_los_angeles,
    raw.temp_c_riverside,
    raw.temp_c_san_diego,
    raw.temp_c_san_francisco,
    raw.temp_c_san_jose,
    raw.temp_c_sacramento,
    raw.temp_c_fresno
"""


def raw_row(datetime_local="2020-06-01 12:00:00-07:00"):
    row = {
        "datetime_local": datetime_local,
        "is_holiday_statutory": False,
        "is_holiday_observed": False,
        "is_holiday_ca_statutory": False,
        "is_holiday_ca_observed": False,
        "is_dst_transition_day": False,
        "temp_pop_wt_c": 25.0,
        "shortwave_radiation_pop_wt_wm2": 350.0,
        "cloud_cover_pop_wt_pct": 20.0,
        "temp_c_los_angeles": 26.0,
        "temp_c_riverside": 28.0,
        "temp_c_san_diego": 22.0,
        "temp_c_san_francisco": 19.0,
        "temp_c_san_jose": 24.0,
        "temp_c_sacramento": 27.0,
        "temp_c_fresno": 31.0,
    }
    return row


def database_connection():
    config = {}
    env_path = ROOT / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, _, value = stripped.partition("=")
                config[key.strip()] = value.strip()
    required = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    values = {key: os.getenv(key) or config.get(key) for key in required}
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise unittest.SkipTest(f"Database credentials missing: {missing}")

    import psycopg2

    return psycopg2.connect(
        host=(
            os.getenv("POSTGRES_HOST")
            or config.get("POSTGRES_HOST")
            or "localhost"
        ),
        port=os.getenv("POSTGRES_PORT") or config.get("POSTGRES_PORT") or "5432",
        dbname=values["POSTGRES_DB"],
        user=values["POSTGRES_USER"],
        password=values["POSTGRES_PASSWORD"],
    )


class FeatureValidationTests(unittest.TestCase):
    def test_raw_input_without_demand_columns_is_transformed(self):
        raw = raw_row()
        raw["is_holiday_statutory"] = True
        without_extras = transform_raw(pd.DataFrame([raw]))
        with_demand_extras = transform_raw(
            pd.DataFrame([{**raw, "demand_mwh": -1, "demand_source": "ignored"}])
        )

        self.assertEqual(list(without_extras.columns), FEATURES)
        self.assertEqual(without_extras.shape, (1, 15))
        self.assertEqual(without_extras["day_of_week"].tolist(), [0])
        self.assertEqual(without_extras["is_holiday"].tolist(), [1])
        pd.testing.assert_frame_equal(without_extras, with_demand_extras)

    def test_reports_missing_columns_unparsable_datetime_and_weather_errors(self):
        row = raw_row(datetime_local="not-a-time")
        row["temp_pop_wt_c"] = "hot"
        del row["cloud_cover_pop_wt_pct"]

        errors = validate_raw(pd.DataFrame([row]))
        message = "\n".join(errors)

        self.assertIn("cloud_cover_pop_wt_pct", message)
        self.assertIn("datetime_local", message)
        self.assertIn("temp_pop_wt_c must be numeric", message)

    def test_rejects_non_strict_booleans_and_mismatched_calendar_values(self):
        row = raw_row()
        row["is_holiday_observed"] = "true"
        row["hour"] = 11
        row["day_of_week"] = 1
        row["month"] = 7

        errors = validate_raw(pd.DataFrame([row]))
        message = "\n".join(errors)

        self.assertIn("Invalid boolean values in is_holiday_observed", message)
        self.assertIn("hour must be an integer matching datetime_local", message)
        self.assertIn(
            "day_of_week must be an integer matching datetime_local",
            message,
        )
        self.assertIn("month must be an integer matching datetime_local", message)

    def test_rejects_weather_outside_repository_bounds(self):
        row = raw_row()
        row["temp_c_fresno"] = 50.1
        row["shortwave_radiation_pop_wt_wm2"] = -0.1
        row["cloud_cover_pop_wt_pct"] = 100.1

        message = "\n".join(validate_raw(pd.DataFrame([row])))

        self.assertIn("temp_c_fresno must be -10..50 degrees C", message)
        self.assertIn("shortwave_radiation_pop_wt_wm2 must be at least 0 W/m2", message)
        self.assertIn("cloud_cover_pop_wt_pct must be 0..100 percent", message)

    def test_dst_fallback_preserves_local_wall_hour(self):
        rows = []
        for timestamp in (
            "2020-11-01 01:00:00-07:00",
            "2020-11-01 01:00:00-08:00",
        ):
            row = raw_row(timestamp)
            row["is_dst_transition_day"] = True
            row["hour"] = 1
            row["day_of_week"] = 6
            row["month"] = 11
            rows.append(row)

        transformed = transform_raw(pd.DataFrame(rows))
        self.assertEqual(transformed["hour"].tolist(), [1, 1])
        self.assertEqual(transformed["day_of_week"].tolist(), [6, 6])
        self.assertEqual(transformed["is_dst_transition_day"].tolist(), [1, 1])

    def test_dst_spring_forward_skips_nonexistent_local_hour(self):
        rows = []
        for timestamp, hour in (
            ("2020-03-08 01:00:00-08:00", 1),
            ("2020-03-08 03:00:00-07:00", 3),
        ):
            row = raw_row(timestamp)
            row["is_dst_transition_day"] = True
            row["hour"] = hour
            row["day_of_week"] = 6
            row["month"] = 3
            rows.append(row)

        transformed = transform_raw(pd.DataFrame(rows))
        self.assertEqual(transformed["hour"].tolist(), [1, 3])


class WarehouseParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = database_connection()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "conn"):
            cls.conn.close()

    def test_raw_rows_match_training_features_for_same_local_timestamps(self):
        with self.conn.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT {RAW_COLUMNS_SQL}
                FROM raw_data.raw_caiso_hourly AS raw
                WHERE raw._batch_id = (
                    SELECT log.batch_id
                    FROM raw_data.ingestion_log AS log
                    WHERE log.status = 'SUCCESS'
                      AND EXISTS (
                          SELECT 1
                          FROM raw_data.raw_caiso_hourly AS present
                          WHERE present._batch_id = log.batch_id
                      )
                    ORDER BY log.finished_at DESC NULLS LAST,
                             log.started_at DESC NULLS LAST,
                             log.batch_id DESC
                    LIMIT 1
                )
                ORDER BY raw.datetime_utc
                OFFSET 1000
                LIMIT 5;
                """
            )
            raw_rows = cursor.fetchall()
            columns = [description[0] for description in cursor.description]
        raw_sample = pd.DataFrame(raw_rows, columns=columns)
        self.assertFalse(raw_sample.empty, "raw_data sample query returned no rows")
        self.assertTrue(set(REQUIRED_RAW_COLUMNS).issubset(raw_sample.columns))

        raw_features = transform_raw(raw_sample)
        raw_times = parse_local_wall_time(raw_sample["datetime_local"])
        raw_features = raw_features.assign(datetime_local=raw_times)

        training = build_training_frame(self.conn)
        training_sample = training[
            training["datetime_local"].isin(raw_times)
        ].set_index("datetime_local")
        expected = raw_features.set_index("datetime_local")

        self.assertEqual(len(expected), len(training_sample))
        pd.testing.assert_frame_equal(
            expected[FEATURES].sort_index(),
            training_sample[FEATURES].sort_index(),
            check_dtype=True,
            check_exact=False,
            rtol=1e-10,
            atol=1e-10,
        )


if __name__ == "__main__":
    unittest.main()
