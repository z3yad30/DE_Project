"""Train, evaluate, and safely promote the hourly demand model."""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import psycopg2
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.pipeline import Pipeline

from features import FEATURES, build_training_frame

DEFAULT_CUTOFF = "2024-01-01"
DEFAULT_BASELINE_IMPROVEMENT = 0.01
DEFAULT_CURRENT_MODEL_TOLERANCE = 0.01
DEFAULT_KEEP_VERSIONS = 5
MODEL_HYPERPARAMETERS = {
    "max_iter": 120,
    "learning_rate": 0.08,
    "max_leaf_nodes": 31,
    "l2_regularization": 1.0,
    "early_stopping": False,
    "random_state": 42,
}
_LATEST_BATCH_QUERY = """
SELECT log.batch_id
FROM raw_data.ingestion_log AS log
WHERE log.status = 'SUCCESS'
  AND EXISTS (
      SELECT 1
      FROM raw_data.raw_caiso_hourly AS raw
      WHERE raw._batch_id = log.batch_id
  )
ORDER BY log.finished_at DESC NULLS LAST,
         log.started_at DESC NULLS LAST,
         log.batch_id DESC
LIMIT 1;
"""

logger = logging.getLogger("prediction.train")


class PromotionRejected(RuntimeError):
    """Raised when a candidate does not satisfy the promotion gate."""


def build_model() -> Pipeline:
    return Pipeline(
        steps=[
            ("preprocessing", SimpleImputer(strategy="median")),
            (
                "regressor",
                HistGradientBoostingRegressor(**MODEL_HYPERPARAMETERS),
            ),
        ]
    )


def promotion_gate(
    candidate_mae: float,
    baseline_mae: float,
    current_model_mae: float | None,
    *,
    min_baseline_improvement: float,
    current_model_tolerance: float,
) -> tuple[bool, str]:
    """Evaluate the overall-MAE promotion policy without side effects."""

    values = [candidate_mae, baseline_mae]
    if current_model_mae is not None:
        values.append(current_model_mae)
    if any(not np.isfinite(value) or value < 0 for value in values):
        raise ValueError("Promotion MAE values must be finite and non-negative.")
    if baseline_mae == 0:
        return (
            False,
            "baseline overall MAE is zero, so a relative improvement "
            "cannot be demonstrated",
        )
    if not 0 <= min_baseline_improvement < 1:
        raise ValueError("Minimum baseline improvement must be in [0, 1).")
    if current_model_tolerance < 0 or not np.isfinite(current_model_tolerance):
        raise ValueError("Current-model tolerance must be finite and non-negative.")

    baseline_limit = baseline_mae * (1 - min_baseline_improvement)
    if candidate_mae > baseline_limit:
        achieved = 1 - candidate_mae / baseline_mae
        return (
            False,
            "candidate overall MAE "
            f"{candidate_mae:.3f} MWh improves on baseline by "
            f"{achieved:.2%}, below the required "
            f"{min_baseline_improvement:.2%}",
        )

    if current_model_mae is not None:
        current_limit = current_model_mae * (1 + current_model_tolerance)
        if candidate_mae > current_limit:
            if current_model_mae == 0:
                return (
                    False,
                    "candidate overall MAE is non-zero while the active "
                    "model MAE is zero",
                )
            regression = candidate_mae / current_model_mae - 1
            return (
                False,
                "candidate overall MAE "
                f"{candidate_mae:.3f} MWh is {regression:.2%} worse than "
                f"the active model, beyond the allowed "
                f"{current_model_tolerance:.2%}",
            )

    return True, "candidate passed the baseline and active-model MAE gates"


def _atomic_replace(
    destination: Path,
    write_temporary: Callable[[Path], None],
) -> None:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    os.close(file_descriptor)
    temporary_path = Path(temporary_name)
    try:
        write_temporary(temporary_path)
        with temporary_path.open("rb+") as temporary_file:
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, destination)
    finally:
        temporary_path.unlink(missing_ok=True)


def atomic_write_json(destination: Path, contents: dict) -> None:
    serialized = json.dumps(
        contents,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    ) + "\n"
    _atomic_replace(
        Path(destination),
        lambda temporary_path: temporary_path.write_text(
            serialized,
            encoding="utf-8",
        ),
    )


def atomic_write_joblib(destination: Path, estimator: Pipeline) -> None:
    _atomic_replace(
        Path(destination),
        lambda temporary_path: joblib.dump(
            estimator,
            temporary_path,
            compress=3,
        ),
    )


def _metrics(
    rows: pd.DataFrame,
    predictions: np.ndarray,
    peak_mask: np.ndarray,
    hottest_mask: np.ndarray,
) -> dict:
    actual = rows["demand_mwh"].to_numpy(dtype="float64")
    predicted = np.asarray(predictions, dtype="float64")
    subsets = {
        "overall": np.ones(len(rows), dtype=bool),
        "peak_hours": peak_mask,
        "hottest_days": hottest_mask,
    }
    results = {}
    for name, mask in subsets.items():
        count = int(mask.sum())
        if count < 2:
            raise ValueError(
                f"Cannot calculate {name} metrics for fewer than two rows."
            )
        subset_actual = actual[mask]
        subset_predicted = predicted[mask]
        if np.any(subset_actual <= 0):
            raise ValueError("MAPE requires strictly positive demand_mwh.")
        results[name] = {
            "rows": count,
            "mae_mwh": float(mean_absolute_error(subset_actual, subset_predicted)),
            "mape_pct": float(
                np.mean(
                    np.abs(
                        (subset_actual - subset_predicted) / subset_actual
                    )
                )
                * 100
            ),
            "r2": float(r2_score(subset_actual, subset_predicted)),
        }
    return results


def _baseline_predictions(
    train: pd.DataFrame,
    test: pd.DataFrame,
) -> np.ndarray:
    train_keys = train.assign(_is_weekend=train["day_of_week"].ge(5))
    means = train_keys.groupby(
        ["hour", "_is_weekend"],
        observed=True,
    )["demand_mwh"].mean()
    test_keys = pd.MultiIndex.from_arrays(
        [test["hour"], test["day_of_week"].ge(5)],
        names=["hour", "_is_weekend"],
    )
    predictions = means.reindex(test_keys)
    if predictions.isna().any():
        raise ValueError("Baseline has no training mean for a test hour/weekend group.")
    return predictions.to_numpy(dtype="float64")


def _metrics_masks(
    train: pd.DataFrame,
    test: pd.DataFrame,
) -> tuple[list[int], np.ndarray, np.ndarray]:
    peak_hours = sorted(
        train.groupby("hour")["demand_mwh"]
        .mean()
        .nlargest(5)
        .index.astype(int)
        .tolist()
    )
    if len(peak_hours) != 5:
        raise ValueError(
            "Training period must contain at least five distinct local hours."
        )

    peak_mask = test["hour"].isin(peak_hours).to_numpy(dtype=bool)
    test_dates = test["datetime_local"].dt.date
    daily_temperature = test.groupby(test_dates)["temp_pop_wt_c"].mean()
    if daily_temperature.empty:
        raise ValueError("Test period has no dates for hottest-day metrics.")
    hot_day_threshold = float(daily_temperature.quantile(0.90))
    hottest_dates = daily_temperature[
        daily_temperature >= hot_day_threshold
    ].index
    hottest_mask = test_dates.isin(hottest_dates).to_numpy(dtype=bool)
    return peak_hours, peak_mask, hottest_mask


def _safe_pointer_filename(value: object, suffix: str) -> str:
    if (
        not isinstance(value, str)
        or Path(value).name != value
        or not value.startswith("model_")
        or not value.endswith(suffix)
    ):
        raise ValueError(f"Invalid current-model artifact filename: {value!r}")
    return value


def _latest_successful_raw_batch_id(conn) -> str:
    with conn.cursor() as cursor:
        cursor.execute(_LATEST_BATCH_QUERY)
        row = cursor.fetchone()
    if row is None:
        raise ValueError("No successful raw batch with rows is available.")
    return str(row[0])


def _completed_batch_record(model_dir: Path, batch_id: str) -> dict | None:
    marker_path = model_dir / "last_training.json"
    if marker_path.is_file():
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        if not isinstance(marker, dict) or not isinstance(
            marker.get("raw_batch_id"),
            str,
        ):
            raise ValueError("last_training.json has an invalid batch record.")
        if marker["raw_batch_id"] == batch_id:
            return marker

    pointer_path = model_dir / "current.json"
    if not pointer_path.is_file():
        return None
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    if not isinstance(pointer, dict):
        raise ValueError("current.json must contain a JSON object.")
    if pointer.get("raw_batch_id") == batch_id:
        return {
            "raw_batch_id": batch_id,
            "status": "promoted",
            "model_file": pointer.get("model_file"),
        }

    metadata_name = _safe_pointer_filename(
        pointer.get("metadata_file"),
        ".json",
    )
    metadata_path = model_dir / metadata_name
    if not metadata_path.is_file():
        raise FileNotFoundError(
            "current.json references missing model metadata."
        )
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ValueError("Active model metadata must contain a JSON object.")
    if metadata.get("raw_batch_id") == batch_id:
        return {
            "raw_batch_id": batch_id,
            "status": "promoted",
            "model_file": pointer.get("model_file"),
        }
    return None


def _load_current_model(
    model_dir: Path,
) -> tuple[Pipeline | None, str | None]:
    pointer_path = model_dir / "current.json"
    if not pointer_path.exists():
        return None, None

    with pointer_path.open(encoding="utf-8") as pointer_file:
        pointer = json.load(pointer_file)
    model_name = _safe_pointer_filename(pointer.get("model_file"), ".joblib")
    metadata_name = _safe_pointer_filename(
        pointer.get("metadata_file"),
        ".json",
    )
    model_path = model_dir / model_name
    metadata_path = model_dir / metadata_name
    if not model_path.is_file() or not metadata_path.is_file():
        raise FileNotFoundError(
            "current.json references a missing model or metadata file."
        )
    with metadata_path.open(encoding="utf-8") as metadata_file:
        metadata = json.load(metadata_file)
    if metadata.get("feature_list") != list(FEATURES):
        raise ValueError(
            "Active model feature list does not match prediction.features.FEATURES."
        )
    estimator = joblib.load(model_path)
    if not hasattr(estimator, "predict"):
        raise ValueError("Active model artifact does not provide predict().")
    return estimator, model_name


def _date_range(rows: pd.DataFrame) -> dict[str, str | int]:
    times = rows["datetime_local"]
    return {
        "start_local": times.min().isoformat(sep=" "),
        "end_local": times.max().isoformat(sep=" "),
        "rows": int(len(rows)),
    }


def _git_commit() -> str | None:
    root = Path(__file__).resolve().parent.parent
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(
            [git, "rev-parse", "HEAD"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and commit else None


def _prune_versions(
    model_dir: Path,
    keep_versions: int,
    protected_model: str | None,
) -> None:
    model_paths = sorted(
        model_dir.glob("model_*.joblib"),
        key=lambda path: path.name,
        reverse=True,
    )
    keep_names = {path.name for path in model_paths[:keep_versions]}
    if protected_model is not None:
        keep_names.add(protected_model)
    for model_path in model_paths:
        if model_path.name in keep_names:
            continue
        model_path.unlink()
        model_path.with_suffix(".json").unlink(missing_ok=True)


def train_and_promote(
    conn,
    *,
    model_dir: Path,
    cutoff: str | pd.Timestamp = DEFAULT_CUTOFF,
    min_baseline_improvement: float = DEFAULT_BASELINE_IMPROVEMENT,
    current_model_tolerance: float = DEFAULT_CURRENT_MODEL_TOLERANCE,
    keep_versions: int = DEFAULT_KEEP_VERSIONS,
    force_retrain: bool = False,
) -> dict:
    if keep_versions < 1:
        raise ValueError("keep_versions must be at least 1.")
    if not 0 <= min_baseline_improvement < 1:
        raise ValueError("min_baseline_improvement must be in [0, 1).")
    if (
        current_model_tolerance < 0
        or not np.isfinite(current_model_tolerance)
    ):
        raise ValueError(
            "current_model_tolerance must be finite and non-negative."
        )
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)

    cutoff_time = pd.Timestamp(cutoff)
    if pd.isna(cutoff_time) or cutoff_time.tz is not None:
        raise ValueError("cutoff must be a valid timezone-naive local timestamp.")

    raw_batch_id = _latest_successful_raw_batch_id(conn)
    if not force_retrain:
        completed_record = _completed_batch_record(model_dir, raw_batch_id)
        if completed_record is not None:
            logger.info(
                "TRAIN SKIPPED raw_batch_id=%s status=%s model_file=%s",
                raw_batch_id,
                completed_record.get("status", "completed"),
                completed_record.get("model_file", "unknown"),
            )
            return {
                "skipped": True,
                "raw_batch_id": raw_batch_id,
                "training_record": completed_record,
            }
    else:
        logger.info("FORCE RETRAIN raw_batch_id=%s", raw_batch_id)

    frame = build_training_frame(conn)
    missing_features = [name for name in FEATURES if name not in frame.columns]
    if missing_features:
        raise ValueError(f"Training frame is missing features: {missing_features}")
    if frame["datetime_local"].isna().any():
        raise ValueError("Training frame contains missing datetime_local values.")
    if frame["demand_mwh"].isna().any():
        raise ValueError("Training frame contains missing demand_mwh values.")

    train_mask = frame["datetime_local"] < cutoff_time
    test_mask = frame["datetime_local"] >= cutoff_time
    train = frame.loc[train_mask].copy()
    test = frame.loc[test_mask].copy()
    if train.empty or test.empty:
        raise ValueError(
            "The configured cutoff must leave non-empty training and test periods."
        )
    if train["datetime_local"].max() >= cutoff_time:
        raise ValueError("Training rows must be strictly before the cutoff.")
    if test["datetime_local"].min() < cutoff_time:
        raise ValueError("Test rows must be on or after the cutoff.")

    peak_hours, peak_mask, hottest_mask = _metrics_masks(train, test)
    X_train = train.loc[:, FEATURES]
    y_train = train["demand_mwh"].to_numpy(dtype="float64")
    X_test = test.loc[:, FEATURES]

    current_model, current_model_name = _load_current_model(model_dir)
    estimator = build_model()
    estimator.fit(X_train, y_train)

    candidate_predictions = estimator.predict(X_test)
    baseline_predictions = _baseline_predictions(train, test)
    candidate_metrics = _metrics(
        test,
        candidate_predictions,
        peak_mask,
        hottest_mask,
    )
    baseline_metrics = _metrics(
        test,
        baseline_predictions,
        peak_mask,
        hottest_mask,
    )
    current_metrics = None
    if current_model is not None:
        current_metrics = _metrics(
            test,
            current_model.predict(X_test),
            peak_mask,
            hottest_mask,
        )

    promoted, gate_reason = promotion_gate(
        candidate_metrics["overall"]["mae_mwh"],
        baseline_metrics["overall"]["mae_mwh"],
        (
            current_metrics["overall"]["mae_mwh"]
            if current_metrics is not None
            else None
        ),
        min_baseline_improvement=min_baseline_improvement,
        current_model_tolerance=current_model_tolerance,
    )

    created_at = datetime.now(timezone.utc)
    timestamp = created_at.strftime("%Y%m%dT%H%M%S%fZ")
    model_name = f"model_{timestamp}.joblib"
    metadata_name = f"model_{timestamp}.json"
    model_path = model_dir / model_name
    metadata_path = model_dir / metadata_name
    metadata = {
        "created_at_utc": created_at.isoformat().replace("+00:00", "Z"),
        "model_file": model_name,
        "raw_batch_id": raw_batch_id,
        "feature_list": list(FEATURES),
        "cutoff_local": cutoff_time.isoformat(sep=" "),
        "train": _date_range(train),
        "test": _date_range(test),
        "metrics": {
            "candidate": candidate_metrics,
            "baseline": baseline_metrics,
            "current_model_on_test": current_metrics,
        },
        "promotion_gate": {
            "metric": "overall MAE (MWh)",
            "minimum_baseline_improvement": min_baseline_improvement,
            "current_model_tolerance": current_model_tolerance,
            "active_model_file": current_model_name,
            "promoted": promoted,
            "reason": gate_reason,
        },
        "hyperparameters": {
            "pipeline": {
                "preprocessing": {
                    "class": "SimpleImputer",
                    "strategy": "median",
                },
                "regressor": "HistGradientBoostingRegressor",
            },
            "regressor": dict(MODEL_HYPERPARAMETERS),
        },
        "versions": {
            "python": platform.python_version(),
            "scikit_learn": sklearn.__version__,
            "pandas": pd.__version__,
            "numpy": np.__version__,
        },
        "git_commit": _git_commit(),
    }

    try:
        atomic_write_joblib(model_path, estimator)
        atomic_write_json(metadata_path, metadata)
    except Exception:
        model_path.unlink(missing_ok=True)
        metadata_path.unlink(missing_ok=True)
        raise

    if not promoted:
        atomic_write_json(
            model_dir / "last_training.json",
            {
                "raw_batch_id": raw_batch_id,
                "completed_at_utc": datetime.now(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z"),
                "status": "promotion_rejected",
                "model_file": model_name,
                "reason": gate_reason,
            },
        )
        _prune_versions(model_dir, keep_versions, current_model_name)
        raise PromotionRejected(gate_reason)

    atomic_write_json(
        model_dir / "current.json",
        {
            "model_file": model_name,
            "metadata_file": metadata_name,
            "raw_batch_id": raw_batch_id,
            "promoted_at_utc": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
        },
    )
    atomic_write_json(
        model_dir / "last_training.json",
        {
            "raw_batch_id": raw_batch_id,
            "completed_at_utc": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "status": "promoted",
            "model_file": model_name,
            "reason": gate_reason,
        },
    )
    _prune_versions(model_dir, keep_versions, model_name)
    return metadata


def _connect_from_environment():
    required = {
        "POSTGRES_DB": os.getenv("POSTGRES_DB"),
        "POSTGRES_USER": os.getenv("POSTGRES_USER"),
        "POSTGRES_PASSWORD": os.getenv("POSTGRES_PASSWORD"),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise ValueError(f"Missing database environment variables: {missing}")
    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=required["POSTGRES_DB"],
        user=required["POSTGRES_USER"],
        password=required["POSTGRES_PASSWORD"],
    )


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cutoff",
        default=os.getenv("TRAIN_CUTOFF", DEFAULT_CUTOFF),
        help="Local timestamp: train before it, test on/after it.",
    )
    parser.add_argument(
        "--model-dir",
        default=os.getenv("MODEL_DIR", "/models"),
    )
    parser.add_argument(
        "--min-baseline-improvement",
        type=float,
        default=float(
            os.getenv(
                "PROMOTION_MIN_BASELINE_IMPROVEMENT",
                str(DEFAULT_BASELINE_IMPROVEMENT),
            )
        ),
        help="Required relative overall-MAE improvement over baseline.",
    )
    parser.add_argument(
        "--current-model-tolerance",
        type=float,
        default=float(
            os.getenv(
                "PROMOTION_CURRENT_MODEL_TOLERANCE",
                str(DEFAULT_CURRENT_MODEL_TOLERANCE),
            )
        ),
        help="Maximum relative overall-MAE regression versus active model.",
    )
    parser.add_argument(
        "--keep-versions",
        type=int,
        default=int(os.getenv("MODEL_KEEP_VERSIONS", DEFAULT_KEEP_VERSIONS)),
    )
    parser.add_argument(
        "--force-retrain",
        nargs="?",
        const=True,
        default=False,
        type=_parse_boolean_argument,
        metavar="{true,false}",
        help="Train even if the latest successful raw batch was already trained.",
    )
    return parser


def _parse_boolean_argument(value: str | bool) -> bool:
    if isinstance(value, bool):
        return value
    normalized = value.casefold()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    try:
        parser = _argument_parser()
        args = parser.parse_args(argv)
        if not 0 <= args.min_baseline_improvement < 1:
            raise ValueError(
                "--min-baseline-improvement must be in [0, 1)."
            )
        if (
            args.current_model_tolerance < 0
            or not np.isfinite(args.current_model_tolerance)
        ):
            raise ValueError("--current-model-tolerance must be non-negative.")
        if args.keep_versions < 1:
            raise ValueError("--keep-versions must be at least 1.")

        conn = _connect_from_environment()
        try:
            result = train_and_promote(
                conn,
                model_dir=Path(args.model_dir),
                cutoff=args.cutoff,
                min_baseline_improvement=args.min_baseline_improvement,
                current_model_tolerance=args.current_model_tolerance,
                keep_versions=args.keep_versions,
                force_retrain=args.force_retrain,
            )
        finally:
            conn.close()
        if result.get("skipped"):
            return 0
        logger.info(
            "Model promoted: %s; overall MAE=%.3f MWh; baseline MAE=%.3f MWh",
            result["model_file"],
            result["metrics"]["candidate"]["overall"]["mae_mwh"],
            result["metrics"]["baseline"]["overall"]["mae_mwh"],
        )
        return 0
    except PromotionRejected as exc:
        logger.error("PROMOTION REJECTED: %s", exc)
        return 2
    except Exception:
        logger.exception("Training failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
