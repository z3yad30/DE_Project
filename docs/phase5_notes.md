# Phase 5 – Workflow orchestration with Kestra

Status: done. The flow `de_project` / `caiso_pipeline` has been executed on the real dataset (98,968 hourly rows): a fully green run (all 6 tasks succeeded), a run with `inject_failure = true` in which `clean` fails, `pipeline_failed` runs and `load_warehouse` / `quality_checks` are not executed, and re-runs on unchanged data that add only `SKIPPED` rows to `raw_data.ingestion_log` (section 3). Still to be captured: the Kestra **topology** screenshot and the log of the failed `clean` task (section 6).

## 1. What was built

| File | Purpose |
|---|---|
| `docker-compose.yml` | Adds `kestra`, `kestra_db` (Kestra's own metadata database) and `pipeline-image` (builds `de-pipeline:latest`, the image every task runs in). |
| `flows/caiso_pipeline.yaml` | The flow `de_project` / `caiso_pipeline`: five task stages in sequence, an error handler, a daily cron trigger. |
| `scripts/stages.py` | One command per stage: `extract`, `ingest`, `clean`, `load`, `quality`. Exit code 0/1. |
| `scripts/make_kestra_secrets.sh` | Turns the plain Kaggle/database values in `.env` into the base64 `SECRET_*` values Kestra's `secret()` reads. |
| `sql/09_idempotency_counts.sql` | Counts, duplicate checks and a content fingerprint to compare before/after a re-run. |
| `scripts/run_pipeline.py`, `scripts/ingest.py`, `scripts/load_raw.py` | `run_pipeline.py` now also creates the analytical views (they used to be run by hand); `ingest.py` was split into a reusable `run_ingest()` and deletes duplicate downloads; `load_raw.py` is unchanged apart from this (no new helper). |

## 2. The flow

```text
extract -> ingest -> clean -> load_warehouse -> quality_checks -> success
                                  (any failure) -> errors: pipeline_failed
```

| Task | Command | What it does | On failure |
|---|---|---|---|
| `extract` | `stages.py extract` | Downloads the Kaggle ZIP (retries on 5xx/timeouts), writes the untouched CSV to `/data/raw/caiso_hourly_<UTC>.csv`, records path, SHA-256, HTTP status in a manifest. Kestra retries the task once after 1 minute. | Flow stops; nothing is written to the database. |
| `ingest` | `stages.py ingest` | Loads the CSV into `raw_data.raw_caiso_hourly` as text, writes one `raw_data.ingestion_log` row (`SUCCESS`, `SKIPPED` or `FAILED`). | Flow stops; `FAILED` row recorded. |
| `clean` | `stages.py clean` | Cleans the latest successful raw batch, runs the 19 pre-load checks, refreshes `clean_data.stg_caiso_clean`. Commits only if every check passes. | Rollback, flow stops; `dw` untouched. |
| `load_warehouse` | `stages.py load` | In **one transaction**: rebuilds the star schema (`TRUNCATE` + `INSERT`), recreates the six views, runs the 34 post-load SQL checks. Commits only if all pass. | Rollback, `dw` keeps its previous contents, flow stops. |
| `quality_checks` | `stages.py quality` | Re-runs the 34 SQL checks against what is actually committed in `dw`. | Flow fails; the error handler logs it. |

The checks in `load_warehouse` are a commit gate (bad data is never committed). The `quality_checks` task is an independent verification of the committed state and is the step the Kestra UI shows as the quality gate. Both use the same `sql/quality_checks.sql`.

Every task runs inside `de-pipeline:latest` on the `pipeline_net` Docker network, with credentials from Kestra secrets, not from the flow file. The image, runner and environment are repeated on each task because Kestra 2.0 has no `pluginDefaults`. The raw CSVs live in the Docker named volume `raw_files` shared by `extract` and `ingest` (look at them with `docker run --rm -v raw_files:/d alpine ls -l /d`); they are not in `./data/raw/` when the flow runs.

Flow inputs: `inject_failure` (boolean, default `false`). When `true`, the `clean` task runs the existing pre-load failure demo (an injected negative `demand_mwh`) instead of the real stage, which gives a genuine failed task and halted downstream tasks for the demo.

Schedule: daily 06:00 Africa/Cairo. Because the flow is idempotent (section 3), a run on an unchanged dataset is a harmless reload.

`concurrency: limit 1, QUEUE` prevents two executions from writing the same tables at the same time.

## 3. Idempotency mechanism

Goal: running the flow again on the same data must not create duplicate records. The pipeline combines three mechanisms, one per layer.

1. **Raw layer: SHA-256 skip + append-only batches.** `extract` computes the SHA-256 of the downloaded CSV. `ingest` checks `raw_data.ingestion_log` for a `SUCCESS` row with the same hash. If one exists, nothing is loaded, the attempt is logged as `SKIPPED`, and the redundant download is deleted if a byte-identical copy (same SHA-256) is already in the raw folder. If the file is new (a new dataset version), its rows are **appended as a new batch** with its own `_batch_id`; older batches stay untouched for traceability, which is what the raw layer is for. So `raw_caiso_hourly` can legitimately hold several batches; it never holds the same batch twice.
2. **Staging and warehouse: full refresh from exactly one batch.** `clean` reads only the latest successful batch, and `load` does `TRUNCATE` + `INSERT` of staging and every `dw` table inside one transaction. The result depends only on that batch, not on how many times the flow ran.
3. **Constraints as a backstop.** `dw` has primary keys on `datetime_id` (and `(datetime_id, city_id)`), a unique constraint on `datetime_utc`, and the quality checks test PK uniqueness after every load, so a duplicate would fail the run instead of silently landing.

Why not `UPSERT`? The source is a single complete file, not a stream of changes. Replacing the whole warehouse from one validated batch inside one transaction is simpler to reason about and cannot leave a mix of old and new rows. (Incremental loading would need `ON CONFLICT`; that is the natural bonus extension.)

### Evidence on the real dataset (98,968 rows, Kestra flow)

Warehouse state measured with `sql/09_idempotency_counts.sql` after the Kestra runs of 2026-11-29. The re-runs on unchanged data added only `SKIPPED` rows to `raw_data.ingestion_log`.

| Table | Rows |
|---|---|
| `raw_data.raw_caiso_hourly` | 98,968 |
| `clean_data.stg_caiso_clean` | 98,968 |
| `dw.dim_datetime` / `dw.fact_demand` / `dw.fact_weather_weighted` | 98,968 each |
| `dw.dim_city` / `dw.dim_holiday` | 7 / 6 |
| `dw.fact_city_temperature` | 692,776 (= 98,968 x 7 cities) |

- Duplicate checks (`datetime_utc` in `dim_datetime`, `datetime_id` in `fact_demand`, `(datetime_id, city_id)` in `fact_city_temperature`): 0 duplicates each.
- Content fingerprint: `SUM(dw.fact_demand.demand_mwh)` = 2,541,704,550 for the hours 2015-07-01 08:00 UTC to 2026-10-14 23:00 UTC.
- `raw_data.ingestion_log` records every re-run as `SKIPPED` (`rows_fetched` 98,968, `rows_loaded` 0). After the SHA-256 content fix, the skipped runs of 2026-11-29 21:15 and 21:16 UTC point at the surviving file `caiso_hourly_20261129T190826Z.csv` instead of leaving a new 29 MB copy behind.

### Earlier test on synthetic data (local PostgreSQL 16, stage commands run exactly as the flow runs them)

Re-run on the **same** file (second full sequence):

| Table | Before | After |
|---|---|---|
| `raw_data.raw_caiso_hourly` | 12,000 | 12,000 |
| `clean_data.stg_caiso_clean` | 12,000 | 12,000 |
| `dw.dim_datetime` / `dw.fact_demand` / `dw.fact_weather_weighted` | 12,000 each | 12,000 each |
| `dw.fact_city_temperature` | 84,000 | 84,000 |
| `SUM(dw.fact_demand.demand_mwh)` | 321,373,518 | 321,373,518 |
| `raw_data.ingestion_log` | 1 | 2 (the new row is `SKIPPED`) |

The duplicate download was removed from the raw folder. Run on a **changed** file (12,000 + 100 newer hours): the second batch was appended to raw (24,100 raw rows across 2 batches), while `dw.fact_demand` held 12,100 rows with 0 duplicate `datetime_utc`.

Run on **bad** data (10% null `demand_reported_mwh`, limit 1%): `clean` failed with `DQ FAIL [demand_reported_mwh_null_share]: 10.033% NULL (1209 rows; maximum 1.000%)`, exit 1, the later stages did not run, and `dw` was unchanged (12,100 rows, same demand total).

These numbers come from generated test data; the measurement on the real batch is in the section above.

## 4. Secrets and configuration

- Plain values stay in `.env` (git-ignored). `./scripts/make_kestra_secrets.sh` writes `SECRET_KAGGLE_USERNAME`, `SECRET_KAGGLE_KEY`, `SECRET_POSTGRES_PASSWORD` (base64). Flows read them as `{{ secret('KAGGLE_KEY') }}`.
- Non-secret settings reach flows as `{{ envs.postgres_user }}`, `{{ envs.postgres_db }}`, `{{ envs.pipeline_network }}`, `{{ envs.kaggle_dataset }}` (Kestra exposes `ENV_*` variables that way).
- Open-source Kestra secrets are not encrypted at rest and every flow on the instance can read them. Acceptable for a local course project; say so if asked.
- The Kestra container runs as root and mounts the Docker socket so it can start task containers. Again acceptable locally, not for production.

## 5. Known limitations (be upfront about these)

- **Fail-closed on a bad batch.** `clean` always uses the latest successful raw batch. If a bad file is ingested and then the source re-serves an *older* file that was already loaded, ingestion skips it and the pipeline keeps failing on the bad batch until a genuinely new file arrives (or the bad batch is removed from `raw_data`). The warehouse is never corrupted, but it does not self-heal to the older version.
- **Raw history grows.** Each new dataset version appends a full batch (about 99k rows for the real file). There is no retention policy.
- **`TRUNCATE` locks readers.** A dashboard query issued while `load_warehouse` is running waits until the transaction commits (seconds), then sees the new data. It never sees a half-loaded warehouse.
- **A failed `extract` is not recorded in `raw_data.ingestion_log`.** It is visible in the Kestra execution and its logs, not in the database.
- **Flow files load at Kestra startup.** After editing `flows/caiso_pipeline.yaml`, run `docker compose up -d --force-recreate kestra` (or edit the flow in the UI).
- **`kestra/kestra:latest` is Kestra 2.0.** The flow was first written against 1.x docs and used `pluginDefaults`, which Kestra 2.0 removed entirely, so the flow was rejected at load. It now repeats the image, Docker runner and environment on every task. Because `latest` moves, pin the image in `.env` now that the flow runs (`KESTRA_IMAGE=kestra/kestra@sha256:<digest>` or an exact tag; see `.env.example`); otherwise a future release can break the project the same way.

## 6. What is left

1. Capture the Kestra **topology** view (Topology tab of the flow page) and the **log of the failed `clean` task** from a run with `inject_failure = true`. The green-run and failed-run Gantt traces are already captured.
2. Pin the Kestra image in `.env` (see the last limitation in section 5).
3. Optional: save the `sql/09_idempotency_counts.sql` output from before and after a re-run under `docs/evidence/`.

## 7. Verified without Docker

- Every stage command (`extract` with a faked Kaggle response, `ingest`, `clean`, `load`, `quality`) ran with exit code 0 against PostgreSQL 16; 34 post-load checks passed; the six views were created.
- Idempotent re-run, changed-data run and bad-data failure behaved as in section 3.
- `docker compose config` renders `docker-compose.yml`; the rendered `KESTRA_CONFIGURATION` parses as YAML; `flows/caiso_pipeline.yaml` parses as YAML.
- `make_kestra_secrets.sh` round-trips values (including `+`, `/`, `=` in a password) and does not duplicate lines when run twice.
