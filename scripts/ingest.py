
import os
import csv
import hashlib
import sys
import uuid
import time
from datetime import datetime, timezone

from logging_config import get_logger
from extract import fetch_source
from load_raw import (
    ensure_schema,
    already_loaded,
    load_csv,
    record_run
)

logger = get_logger("ingest")

RAW_DIR = os.environ.get("RAW_DIR", "data/raw")


def get_http_status(error):
    for candidate in (error, error.__cause__):
        response = getattr(candidate, "response", None)
        if response is not None:
            status_code = getattr(response, "status_code", None)
            if status_code is not None:
                return status_code
    return None


def count_csv_rows(csv_path):
    """Count CSV data rows without counting the header."""
    with open(csv_path, "r", newline="", encoding="utf-8") as file:
        reader = csv.reader(file)
        next(reader, None)  # Skip the header
        return sum(1 for row in reader)


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_identical_file(new_path, sha256):
    """Return the name of another CSV in the same folder with identical content."""
    folder = os.path.dirname(new_path)
    new_name = os.path.basename(new_path)
    new_size = os.path.getsize(new_path)
    for name in sorted(os.listdir(folder)):
        candidate = os.path.join(folder, name)
        if (
            name == new_name
            or not name.lower().endswith(".csv")
            or os.path.getsize(candidate) != new_size
        ):
            continue
        if file_sha256(candidate) == sha256:
            return name
    return None


def discard_duplicate_download(new_path, sha256):
    """Delete a freshly downloaded CSV that is byte-identical to one already kept.

    Compares file content (SHA-256) with the other CSVs in the raw folder, not
    the file name stored in the ingestion log, because that file may live in a
    different folder or volume. The first copy always stays on disk, so no raw
    data is lost and scheduled runs do not pile up identical 29 MB files.
    Returns the name of the surviving copy, or None if this file is kept.
    """
    new_name = os.path.basename(new_path)
    twin = find_identical_file(new_path, sha256)
    if twin is None:
        logger.info(
            "Kept %s: no identical copy in this folder, so it is the raw copy",
            new_name,
        )
        return None
    os.remove(new_path)
    logger.info("Removed duplicate download %s (identical to %s)", new_name, twin)
    return twin


def run_ingest(fetch):
    """Run one ingestion attempt; `fetch` returns a SourceResult."""
    batch_id = uuid.uuid4().hex[:12]
    started_at = datetime.now(timezone.utc)
    start_time = time.time()

    status = "SUCCESS"
    http_status = None
    source_file = None
    sha256 = None
    rows_fetched = 0
    rows_loaded = 0
    error_message = None
    exit_code = 0

    logger.info("START batch=%s", batch_id)

    try:
        # 1. Create the database schema and tables
        ensure_schema()

        # 2. Download and save the raw dataset
        result = fetch()

        source_file = os.path.basename(result.path)
        sha256 = result.sha256
        http_status = result.http_status

        # 3. Count the rows in the downloaded CSV
        rows_fetched = count_csv_rows(result.path)
        logger.info("Records fetched: %s", rows_fetched)
        if rows_fetched == 0:
            raise ValueError("Downloaded CSV contains no data rows")

        # 4. Check whether this exact file was already loaded
        if already_loaded(result.sha256):
            logger.info("SKIP: this exact file was already loaded")
            status = "SKIPPED"
            try:
                kept_name = discard_duplicate_download(
                    result.path, result.sha256
                )
                if kept_name:
                    # The log should point at a file that still exists.
                    source_file = kept_name
            except Exception:
                logger.exception("Could not clean up duplicate download")

        else:
            # 5. Load the CSV into PostgreSQL
            rows_loaded = load_csv(result.path, batch_id)

            logger.info(
                "Records loaded into raw_data.raw_caiso_hourly: %s",
                rows_loaded
            )

            # 6. Make sure no rows were lost
            if rows_loaded != rows_fetched:
                raise ValueError(
                    f"Row count mismatch: fetched={rows_fetched}, "
                    f"loaded={rows_loaded}"
                )

    except Exception as error:
        status = "FAILED"
        exit_code = 1
        error_message = str(error)
        if http_status is None:
            http_status = get_http_status(error)
        logger.exception("Ingestion failed")

    finally:
        # 7. Record the ingestion attempt in PostgreSQL
        try:
            record_run(
                batch_id,
                started_at,
                status,
                http_status,
                source_file,
                sha256,
                rows_fetched,
                rows_loaded,
                error_message
            )
        except Exception:
            logger.exception("Could not write ingestion log to PostgreSQL")
            if status != "FAILED":
                status = "FAILED"
                exit_code = 1

        # 8. Print the final summary
        elapsed = time.time() - start_time

        logger.info(
            "SUMMARY batch=%s status=%s http=%s fetched=%s "
            "loaded=%s seconds=%.1f",
            batch_id,
            status,
            http_status,
            rows_fetched,
            rows_loaded,
            elapsed
        )

    return exit_code


def main():
    """Download from Kaggle and ingest in one step (compose `ingest` service)."""
    return run_ingest(lambda: fetch_source(RAW_DIR))


if __name__ == "__main__":
    sys.exit(main())
