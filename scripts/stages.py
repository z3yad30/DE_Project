"""Run one pipeline stage per invocation (used by the Kestra flow).

    python scripts/stages.py extract   # Kaggle -> timestamped raw CSV + manifest
    python scripts/stages.py ingest    # raw CSV -> raw_data schema (+ ingestion_log)
    python scripts/stages.py clean     # raw batch -> cleaned staging (pre-load checks)
    python scripts/stages.py load      # staging -> dw star schema + views (+ DQ gate)
    python scripts/stages.py quality   # independent post-load SQL checks on dw

Every stage returns exit code 0 on success and 1 on failure, so the
orchestrator stops all downstream tasks when a stage fails.

Transaction policy (same as run_pipeline.py):
  * `clean` commits only the staging refresh, and only if the pre-load checks pass.
  * `load` rebuilds dw and the views and runs the post-load SQL checks in ONE
    transaction; it commits only if every check passes, otherwise dw keeps its
    previous contents.
  * `quality` re-checks what is actually committed in dw.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from logging_config import get_logger

logger = get_logger("stages")

RAW_DIR = os.environ.get("RAW_DIR", "data/raw")
MANIFEST_NAME = "_latest_extract.json"


def manifest_path() -> Path:
    return Path(RAW_DIR) / MANIFEST_NAME


def stage_extract() -> None:
    from extract import fetch_source

    result = fetch_source(RAW_DIR)
    manifest = {
        "path": result.path,
        "sha256": result.sha256,
        "http_status": result.http_status,
        "size_bytes": result.size_bytes,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
    }
    manifest_path().write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    logger.info(
        "EXTRACT OK file=%s sha256=%s http=%s bytes=%s",
        result.path,
        result.sha256,
        result.http_status,
        result.size_bytes,
    )


def stage_ingest() -> None:
    from extract import SourceResult
    from ingest import run_ingest

    path = manifest_path()
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found: run the extract stage first"
        )
    data = json.loads(path.read_text(encoding="utf-8"))

    def fetch():
        return SourceResult(
            path=data["path"],
            http_status=data["http_status"],
            sha256=data["sha256"],
            size_bytes=data["size_bytes"],
        )

    exit_code = run_ingest(fetch)
    if exit_code != 0:
        raise RuntimeError("Ingestion failed; see log above")


def stage_clean() -> None:
    from clean import clean_batch, load_staging
    from load_raw import connect
    from preload_checks import run_preload_checks

    connection = connect()
    try:
        dataframe, stats = clean_batch(connection)
        logger.info(
            "CLEAN rows_raw=%s rows_clean=%s exact_duplicates_removed=%s",
            stats.rows_before,
            stats.rows_after,
            stats.exact_duplicates_removed,
        )
        run_preload_checks(dataframe, expected_raw_rows=stats.rows_before)
        load_staging(connection, dataframe)
        connection.commit()
        logger.info("CLEAN OK staging committed rows=%s", stats.rows_after)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def stage_load() -> None:
    from load_raw import connect
    from run_pipeline import get_dw_counts, load_warehouse
    from run_quality import run_quality

    connection = connect()
    try:
        load_warehouse(connection)
        # Gate: all post-load checks must pass before anything is committed.
        run_quality(connection)
        connection.commit()
        logger.info("LOAD OK dw committed %s", get_dw_counts(connection))
    except Exception:
        connection.rollback()
        logger.error("LOAD FAILED: transaction rolled back, dw unchanged")
        raise
    finally:
        connection.close()


def stage_quality() -> None:
    from load_raw import connect
    from run_quality import run_quality

    connection = connect()
    try:
        results = run_quality(connection)
        logger.info("QUALITY OK checks_passed=%s", len(results))
    finally:
        connection.close()


STAGES = {
    "extract": stage_extract,
    "ingest": stage_ingest,
    "clean": stage_clean,
    "load": stage_load,
    "quality": stage_quality,
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("stage", choices=sorted(STAGES))
    args = parser.parse_args(argv)

    started = time.perf_counter()
    logger.info("STAGE START name=%s", args.stage)
    try:
        STAGES[args.stage]()
    except Exception as exc:
        logger.error(
            "STAGE FAILED name=%s seconds=%.1f error=%s: %s",
            args.stage,
            time.perf_counter() - started,
            type(exc).__name__,
            exc,
        )
        return 1
    logger.info(
        "STAGE OK name=%s seconds=%.1f",
        args.stage,
        time.perf_counter() - started,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
