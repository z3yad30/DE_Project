# Project Guide

This guide explains how the project works, from the idea down to every file. Read the [README](README.md) first for the 5-minute version and the run commands. Use [OPERATIONS.md](OPERATIONS.md) when you need a specific command or a fix, and [docs/DEMO.md](docs/DEMO.md) when you present.

**Contents**

1. [The project in one page](#1-the-project-in-one-page)
2. [The dataset](#2-the-dataset)
3. [Concepts used in this project](#3-concepts-used-in-this-project)
4. [Architecture](#4-architecture)
5. [Services](#5-services)
6. [The pipeline stage by stage](#6-the-pipeline-stage-by-stage)
7. [Data model and analytical views](#7-data-model-and-analytical-views)
8. [Guided tour: run it and see what it does](#8-guided-tour-run-it-and-see-what-it-does)
9. [How to read the output](#9-how-to-read-the-output)
10. [Configuration](#10-configuration)
11. [File inventory](#11-file-inventory)

## 1. The project in one page

**Goal.** Show how California's hourly electricity demand relates to temperature, sunshine and the calendar, with a pipeline that is automated, validated and safe to re-run.

**What it does.** Every run downloads the dataset from Kaggle, keeps the original file, loads it untouched into PostgreSQL, cleans it, checks it, rebuilds a star-schema warehouse and answers three analytical questions with SQL views. Kestra runs all of this in order and on a daily schedule. If any step fails, the later steps do not run and the warehouse keeps its last good data.

**What you can do with it:**

- Press **Execute** in Kestra and watch five stages run, then query the warehouse.
- Run the flow again and see that nothing is duplicated.
- Start a run with `inject_failure = true` and see a failure stop the pipeline.
- Query the six analytical views for the three questions.

**Technology.** Docker Compose, PostgreSQL 16, Python 3.11 (pandas, psycopg2, requests), SQL, Kestra 2.0.

**Status.** Phases 1 to 6 are done (Phase 6: dashboard, final documentation, demo; see docs/phase6_notes.md). The phase table is in the README.

## 2. The dataset

| | |
|---|---|
| Name | CAISO Hourly Demand + Population-Weighted Weather |
| Source | https://www.kaggle.com/datasets/arimancy/caiso-hourly-demand-weather |
| Publisher / license | Arimancy LLC / CC BY 4.0 |
| Size | 98,968 rows x 35 columns (one row per hour) |
| Period | July 2015 to October 2026 |
| Demand | EIA-930 hourly grid data (cleaned by Catalyst Cooperative / PUDL) plus a short recent tail from the EIA API. CAISO covers roughly 80% of California load. |
| Weather | ERA5 reanalysis (via Open-Meteo) at 7 cities (Los Angeles, Riverside, San Diego, San Francisco, San Jose, Sacramento, Fresno), combined with Census population weights. |

The 35 source columns are listed in `sql/01_raw_schema.sql`. What the data looks like (missing values, time conventions, ranges) is in [docs/phase2_profiling_details.md](docs/phase2_profiling_details.md).

**Analytical questions** (the README lists them in full):

- **Q1** temperature and demand, and where demand starts to rise fast.
- **Q2** the midday demand dip by season and year, and its link to sun and cloud.
- **Q3** hour, weekend and holiday effects on peak demand, and which city's temperature explains demand best.

## 3. Concepts used in this project

| Term | Meaning here |
|---|---|
| **Image** | A packaged template for a container. `de-pipeline:latest` holds Python, the pipeline scripts and the SQL files. |
| **Container** | A running instance of an image, isolated from your machine. |
| **Dockerfile** | The recipe for building an image (`scripts/Dockerfile`). |
| **Docker Compose** | The tool that starts all the containers from `docker-compose.yml`. |
| **Service** | One named container definition in the Compose file, such as `postgres` or `kestra`. |
| **Profile** | An optional service group. `ingest` and `clean` have profiles, so `docker compose up -d` does not start them; you run them on demand. |
| **Network** | A private network (`pipeline_net`). Containers reach each other by service name, so the database is `postgres`, not `localhost`. |
| **Named volume** | Docker-managed storage that survives `down`, for example `pgdata`. `down -v` deletes it. |
| **Bind mount** | A host folder shared with a container, for example `./data/raw` to `/data/raw`. |
| **Healthcheck** | A repeated readiness test. `postgres` uses `pg_isready`; services that depend on it wait until it passes. |
| **Flow, task, execution** | In Kestra, a flow is the pipeline definition (YAML), a task is one step, an execution is one run of the flow. |
| **Trigger, input** | A trigger starts a flow (here a daily cron). An input is a parameter you choose when you start it (`inject_failure`). |
| **Schema** | A namespace inside a PostgreSQL database: `raw_data`, `clean_data`, `dw`. |
| **Star schema** | Fact tables (measurements) around dimension tables (descriptions such as time or city). |
| **Grain** | What one row of a table represents, for example "one hour" or "one hour in one city". |
| **Batch** | The rows loaded from one downloaded file, tagged with a `_batch_id`. |
| **Transaction** | A group of database changes that is committed together or rolled back together. |
| **Idempotent** | Running the pipeline again on the same data gives the same result and no duplicates. |

## 4. Architecture

```text
Kaggle ZIP
   |  extract         original CSV, untouched, with a SHA-256 fingerprint
   v
raw files  --------->  ingest   -> raw_data.raw_caiso_hourly   (35 columns as text + batch metadata)
                                   raw_data.ingestion_log      (one row per attempt)
   |
   |  clean           typed data + 19 pre-load checks
   v
clean_data.stg_caiso_clean        (one row per UTC hour)
   |
   |  load_warehouse  star schema + 6 views + 34 post-load checks, one transaction
   v
dw.*                              (dim_datetime, dim_city, dim_holiday, 3 fact tables, 6 views)
   |
   |  quality_checks  the same 34 checks again on the committed data
   v
success
```

Kestra runs these five stages as tasks of one flow. Each task starts a container from `de-pipeline:latest` and runs one command: `python scripts/stages.py <stage>`. A stage exits `0` on success and `1` on failure, and Kestra does not start any task after a failed one.

**Design decisions**

- **Layers.** Raw data is stored untouched, so any later problem can be traced back to the original. Cleaning and modeling happen in separate schemas and never modify the raw rows.
- **Two quality tiers.** Python checks catch bad data before anything is written; SQL checks verify keys, relationships and counts after the load.
- **Commit gate.** The warehouse is rebuilt and checked inside one transaction. Bad data is never committed.
- **Full refresh, not upsert.** The source is one complete file, so the warehouse is rebuilt from one batch each time. That is simple to reason about and cannot leave a mix of old and new rows.

**Two ways to run it**

| | Kestra flow | Command line |
|---|---|---|
| Start | Kestra UI at http://localhost:8085, or the daily trigger | `docker compose run --rm ingest`, then `docker compose run --rm --build clean` |
| Stages | `extract`, `ingest`, `clean`, `load_warehouse`, `quality_checks` as five tasks | `ingest` service does extract + ingest; `clean` service does clean, load and checks in one run |
| Transactions | `clean` commits staging, `load_warehouse` commits `dw`, separately | One transaction for staging, `dw` and checks |
| Raw CSVs | Docker volume `raw_files` | Host folder `./data/raw/` |

The Kestra flow is the main way to run the project. The command line is for debugging and for the earlier phases' demos.

## 5. Services

`docker compose up -d` starts everything in the first table. The second table is run on demand. All services share the network `pipeline_net`.

| Service (container) | Role | Details |
|---|---|---|
| `postgres` (`pg_db`) | Analytical database: `raw_data`, `clean_data`, `dw` | PostgreSQL 16, host port 5432, data in volume `pgdata`, healthcheck `pg_isready`. |
| `pgadmin` (`pg_admin`) | Web UI for the database | http://localhost:8080, starts after `postgres` is healthy, state in `pgadmin_data`. Register the server with host `postgres`. |
| `pipeline-image` (`pipeline_image_build`) | Builds `de-pipeline:latest` and exits | Kestra runs every task in this image, so it must exist first. It exits with code 0 on purpose; do not be surprised that it is not "running". |
| `kestra_db` | Kestra's own metadata database | PostgreSQL 16, internal only, data in `kestra_db_data`. Separate from `postgres`, so pipeline data is untouched. |
| `kestra` | Orchestrator: UI, scheduler, runner | http://localhost:8085 (`KESTRA_PORT`). Starts after `kestra_db`, `postgres` and `pipeline-image`. Loads `flows/` at startup (read-only mount). Image pinned by digest. |

| On-demand service | Run with | Role |
|---|---|---|
| `ingest` | `docker compose run --rm ingest` | Extract + ingest from the command line; mounts `./data/raw` to `/data/raw`. |
| `clean` | `docker compose run --rm --build clean` | Runs `scripts/run_pipeline.py`: clean, pre-load checks, staging, warehouse, views, post-load checks. Also used to run any script, for example `docker compose run --rm clean python scripts/run_quality.py`. |

**How Kestra starts task containers.** The `kestra` container mounts the host's Docker socket and runs as root, so its Docker task runner can start a new container per task, attached to `pipeline_net` and sharing the volume `raw_files` (created automatically on the first run). This is acceptable for a local course project and not for production.

**Other volumes:** `kestra_data` (Kestra's storage); `/tmp/kestra-wd` (Kestra's temporary working directory, a host folder).

## 6. The pipeline stage by stage

### extract

`scripts/extract.py`, started by `stages.py extract`.

- Downloads the dataset ZIP from Kaggle with your credentials. Connection errors, timeouts and HTTP 5xx are retried up to `MAX_RETRIES` times with waits of 2, 4, ... seconds. HTTP 401, 403 and 404 fail at once with a readable message.
- Requires exactly one CSV in the ZIP and writes it unchanged to `caiso_hourly_<UTC timestamp>.csv`.
- Calculates its SHA-256 (a fingerprint of the content) and size, and writes a small manifest `_latest_extract.json` so the next stage knows which file to load.
- Kestra retries this task once after one minute.

### ingest

`scripts/ingest.py` and `scripts/load_raw.py`, started by `stages.py ingest`.

1. Creates a 12-character batch ID and makes sure `raw_data` exists (`sql/01_raw_schema.sql`).
2. Counts the CSV rows (without the header). An empty file fails the run.
3. Looks in `raw_data.ingestion_log` for a `SUCCESS` row with the same SHA-256. If there is one, nothing is loaded: the attempt is logged as `SKIPPED`, and the redundant download is deleted if an identical copy is already in the raw folder.
4. Otherwise it checks that the CSV header matches the raw table, copies the rows into a temporary table with PostgreSQL `COPY`, and appends them to `raw_data.raw_caiso_hourly` with three extra columns: `_batch_id` (which run), `_source_file` (which file), `_ingested_at` (when).
5. Compares rows fetched with rows loaded (a mismatch fails the run) and always tries to write a row to `raw_data.ingestion_log` (`SUCCESS`, `SKIPPED` or `FAILED`, with HTTP status, counts, SHA-256 and error text).

All 35 source columns are stored as `TEXT` on purpose: the raw layer must not reinterpret anything.

### clean

`scripts/clean.py` and `scripts/preload_checks.py`, started by `stages.py clean`.

1. Picks the latest `SUCCESS` batch that actually has raw rows and reads only that batch. The raw table is never modified.
2. Cleans it: trims text, turns empty strings into NULL, parses timestamps, numbers, integers and booleans, converts the local timestamp to `America/Los_Angeles` time and checks it against the source's local hour. Exact duplicate rows are removed; a repeated UTC timestamp with different content is rejected. Existing NULLs are kept, never invented away.
3. Runs the 19 pre-load checks (columns, types, row counts, timestamp key, demand, null shares, value ranges). If one fails, nothing is written.
4. Replaces `clean_data.stg_caiso_clean` with the typed batch and commits.

Invalid values are rejected, not repaired. The cleaning decisions and their counts are in [docs/phase3_notes.md](docs/phase3_notes.md#2-cleaning).

### load_warehouse

`scripts/run_pipeline.py`, `sql/04_schema_dw.sql`, `sql/05_load_dw.sql`, `sql/06` to `08`, started by `stages.py load`.

In **one transaction** it creates the warehouse tables if needed, empties them (`TRUNCATE`), reloads the dimensions and then the facts from staging, recreates the six analytical views, and runs the 34 post-load SQL checks. It commits only if every check passes. Otherwise it rolls back and `dw` keeps its previous contents.

### quality_checks

`scripts/run_quality.py` with `sql/quality_checks.sql`, started by `stages.py quality`. Re-runs the same 34 checks against what is actually committed. The checks inside `load_warehouse` are the gate; this task is an independent verification and the visible quality step in the Kestra UI. The rules and thresholds are in [DATA_QUALITY.md](DATA_QUALITY.md).

### Failure handling

- A failed stage exits with code 1 and prints `STAGE FAILED` with the error.
- Kestra skips every later task and runs the `pipeline_failed` error handler, which logs the failed execution.
- Only `clean` and `load_warehouse` write analytical data, and both roll back on failure, so `raw_data` may hold a new batch but `clean_data` and `dw` never hold half-loaded data.
- The flow input `inject_failure = true` makes the `clean` task run the pre-load failure demo (an injected negative demand), which gives a real failed task for demonstrations.

### Why re-running is safe (idempotency)

Three mechanisms, one per layer: the raw layer skips a file whose SHA-256 was already loaded, staging and `dw` are rebuilt from exactly one batch, and primary keys plus the post-load checks would fail the run if a duplicate ever appeared. The full explanation, the limits and the measured evidence are in [docs/phase5_notes.md](docs/phase5_notes.md#3-idempotency-mechanism).

## 7. Data model and analytical views

| Schema.table | One row is... |
|---|---|
| `raw_data.raw_caiso_hourly` | one source CSV record in one loaded batch (35 text columns + metadata) |
| `raw_data.ingestion_log` | one ingestion attempt (status, counts, SHA-256, error) |
| `clean_data.stg_caiso_clean` | one UTC hour, typed, key `datetime_utc` |
| `dw.dim_datetime` | one UTC hour with local time, year, month, season, hour, weekday and holiday reference |
| `dw.dim_holiday` | one distinct combination of the four holiday flags |
| `dw.dim_city` | one of the seven cities |
| `dw.fact_demand` | one hour: demand and where it came from |
| `dw.fact_weather_weighted` | one hour: population-weighted weather and heating/cooling measures |
| `dw.fact_city_temperature` | one hour in one city: temperature (seven rows per hour) |

Keys, constraints and indexes are in `sql/04_schema_dw.sql`; the reasons for the design are in [docs/phase3_notes.md](docs/phase3_notes.md#3-warehouse-design) and the diagram is in [docs/er_diagram.md](docs/er_diagram.md) ([PNG](docs/er_diagram.png)).

| Question | File | Views | Idea |
|---|---|---|---|
| Q1 | `sql/06_views_q1.sql` | `dw.v_q1_demand_by_temp_bin`, `dw.v_q1_demand_slope` | Average demand per 2 degC temperature bin, and the change from the previous bin. |
| Q2 | `sql/07_views_q2.sql` | `dw.v_q2_load_shape_by_year_season_hour`, `dw.v_q2_midday_dip` | Hourly load shape by year and season, and the evening-ramp minus midday demand difference. |
| Q3 | `sql/08_views_q3.sql` | `dw.v_q3_peak_by_hour_weekend_holiday`, `dw.v_q3_city_temp_demand_corr` | Peak demand by hour, weekend and holiday; correlation of each city's temperature with demand, ranked. |

The joins and sample results are in [docs/phase3_notes.md](docs/phase3_notes.md#4-analytical-views).

## 8. Guided tour: run it and see what it does

After the README's [Run it](README.md#run-it) steps have finished:

1. **Check the stack.** `docker compose ps` should show `pg_db` healthy, plus `pg_admin`, `kestra_db` and `kestra` running. `docker compose ps -a` also lists `pipeline_image_build` as `Exited (0)`, which is expected.
2. **Run the flow.** In Kestra open flow `caiso_pipeline`, press **Execute**, and open the **Gantt** tab. Five tasks turn green (about a minute on a warm machine; `extract` depends on Kaggle speed) and the `success` task logs the end. Open any task's **Logs** to read its output (see [How to read the output](#9-how-to-read-the-output)).
3. **Look at the data.** Load `.env` into your shell (see [OPERATIONS.md](OPERATIONS.md#1-before-you-start)), then run `sql/10_inspect_warehouse.sql` for raw, clean and warehouse row counts and the key list, and `sql/09_idempotency_counts.sql` for the duplicate checks and fingerprint.
4. **Query the answers.** `SELECT * FROM dw.v_q3_city_temp_demand_corr ORDER BY correlation_rank;` ranks the cities. The other five views are listed in section 7.
5. **Run the flow again.** Counts and fingerprint do not change; `raw_data.ingestion_log` gets one more `SKIPPED` row.
6. **Break it on purpose.** Execute with `inject_failure` switched on. `clean` fails (red), `pipeline_failed` runs, and `load_warehouse` and `quality_checks` never start. The warehouse still has its previous data.

## 9. How to read the output

**Docker Compose**

| You see | Meaning |
|---|---|
| `pipeline_image_build` is `Exited (0)` | Normal. It only builds the image and stops. |
| `ingest` or `clean` not listed in `docker compose ps` | Normal. They are on-demand and disappear after `run --rm`. |
| `postgres` is `starting`, then `healthy` | The healthcheck has not passed yet. Dependent services wait for it. |

**Ingestion** (`ingest` service or the Kestra `ingest` task)

| Line | Meaning |
|---|---|
| `START batch=<id>` | A run began; the ID tags its rows. |
| `Records fetched: N` | Data rows in the CSV, header excluded. |
| `SKIP: this exact file was already loaded` | A `SUCCESS` log row has the same SHA-256, so nothing is loaded. |
| `Records loaded into raw_data.raw_caiso_hourly: N` | Rows appended by this run. |
| `SUMMARY batch=... status=... http=... fetched=... loaded=... seconds=...` | The result. `http=None` means no HTTP response was recorded (for example, missing credentials). |

`ingestion_log.status`: `SUCCESS` = new file loaded and counts match; `SKIPPED` = identical content already loaded, `rows_loaded` is 0; `FAILED` = extraction, header check, load, count check or logging failed (exit code 1). `SUCCESS` and `SKIPPED` exit with 0.

**Stages** (`stages.py`, shown in the Kestra task logs)

| Line | Meaning |
|---|---|
| `STAGE START name=...` / `STAGE OK name=... seconds=...` | The stage began / finished with exit 0. |
| `EXTRACT OK file=... sha256=... http=200 bytes=...` | The CSV and its fingerprint. |
| `CLEAN rows_raw=N rows_clean=N exact_duplicates_removed=0` | Row counts before and after cleaning. |
| `CLEAN OK staging committed rows=N` | Pre-load checks passed and staging was written. |
| `LOAD OK dw committed {...}` | Post-load checks passed; the warehouse row counts follow. |
| `QUALITY OK checks_passed=34` | The committed warehouse passed every SQL check. |
| `STAGE FAILED name=... error=Type: message` | The stage exited with 1; the message says why. |

**Quality checks**

| Line | Meaning |
|---|---|
| `DQ PASS [check_name]` | One check passed. |
| `DQ FAIL [check_name]: message` | One check failed; the message gives the failing row count or percentage. |
| `DQ SUMMARY [post-load]: 34 passed, 0 failed` | Totals for the SQL tier. |
| `PIPELINE SUMMARY status=SUCCESS` | End of the command-line `clean` service. |

**Kestra Gantt.** One bar per task: green = succeeded, red = failed. `success` and `pipeline_failed` are short log tasks. After a failure, later tasks do not appear because Kestra never started them.

## 10. Configuration

Copy `.env.example` to `.env` and edit it. `.env` is git-ignored.

| Variable | Used for |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | The analytical database. |
| `PGADMIN_EMAIL`, `PGADMIN_PASSWORD` | pgAdmin login. |
| `KAGGLE_USERNAME`, `KAGGLE_KEY` | Kaggle API access (Kaggle **Settings -> API**). |
| `KAGGLE_DATASET` | Dataset slug, default `arimancy/caiso-hourly-demand-weather`. |
| `MAX_RETRIES`, `RAW_DIR` | Download retries; where raw CSVs are written for command-line runs. |
| `KESTRA_ADMIN_EMAIL`, `KESTRA_ADMIN_PASSWORD` | Kestra UI login. |
| `KESTRA_DB_PASSWORD`, `KESTRA_PORT` | Kestra's metadata database; the UI port (default 8085). |
| `SECRET_KAGGLE_USERNAME`, `SECRET_KAGGLE_KEY`, `SECRET_POSTGRES_PASSWORD` | Base64 copies of the plain values, written by `scripts/make_kestra_secrets.sh`. Flows read them with `secret()`. |
| `KESTRA_IMAGE`, `PIPELINE_NETWORK` | Optional overrides: the Kestra image (pinned by digest in the Compose file) and the Docker network name. |

Kestra reads `SECRET_*` and flow files only at startup, so after changing either run `docker compose up -d --force-recreate kestra`.

## 11. File inventory

Runtime files (`.env`, `data/`, Python caches) are not source and are not listed.

**Root**

| File | Role |
|---|---|
| `README.md` | Overview and run steps. |
| `PROJECT_GUIDE.md` | This guide. |
| `OPERATIONS.md` | Command reference and troubleshooting. |
| `DATA_QUALITY.md` | The quality rules, thresholds and failure policy. |
| `docker-compose.yml` | All services, volumes and the network. |
| `.env.example` | Template for `.env`. |
| `.dockerignore`, `.gitignore`, `.gitattributes` | Build-context exclusions, Git exclusions (secrets, data, logs), line-ending rules. |

**`scripts/`**

| File | Role |
|---|---|
| `Dockerfile`, `requirements.txt` | Builds the Python 3.11 pipeline image with pinned `requests`, `psycopg2-binary`, `pandas`. |
| `extract.py` | Kaggle download, retries, unchanged CSV, SHA-256. |
| `ingest.py` | One ingestion run: batch ID, skip guard, load, log. |
| `load_raw.py` | Connection, schema setup, header check, `COPY` load, digest lookup, run logging. |
| `clean.py` | Batch selection, typing, duplicate policy, staging refresh. |
| `preload_checks.py` | The 19 Python pre-load checks. |
| `run_pipeline.py` | The command-line pipeline: clean, checks, staging, `dw`, views, post-load checks, commit or rollback. |
| `run_quality.py` | Runs the 34 SQL checks (also standalone). |
| `dq_common.py` | Shared check result type, error class and log format. |
| `stages.py` | One stage per call, used by every Kestra task. |
| `demo_preload_fail.py` | Injects a defect into an in-memory copy to show a pre-load rejection. |
| `demo_quality_fail.py` | Corrupts a copy of `dw` (`dw_test`) to show a post-load failure. |
| `logging_config.py` | UTC-timestamped stdout logging. |
| `make_kestra_secrets.sh` | Writes the base64 `SECRET_*` values into `.env`. |

**`sql/`**

| File | Role |
|---|---|
| `01_raw_schema.sql` | `raw_data` tables and index. |
| `02_raw_proof.sql` | Read-only proof queries on the raw layer. |
| `03_profile_raw.sql` | Profiles the latest raw batch. |
| `04_schema_dw.sql`, `05_load_dw.sql` | Warehouse tables with keys and constraints; the full-refresh load. |
| `06_views_q1.sql`, `07_views_q2.sql`, `08_views_q3.sql` | The six analytical views. |
| `09_idempotency_counts.sql` | Row counts, duplicate checks and fingerprint for re-run comparisons. |
| `10_inspect_warehouse.sql` | Raw/clean/warehouse count comparison and the key list. |
| `quality_checks.sql` | The post-load checks, run by `run_quality.py`. |

**`flows/`**: `caiso_pipeline.yaml`, the Kestra flow (five tasks, error handler, daily trigger).

**`docs/`**

| File | Role |
|---|---|
| `DEMO.md` | Live-demo runbook and likely questions. |
| `phase2_notes.md`, `phase2_profiling_details.md` | Ingestion and raw-data profiling findings. |
| `phase3_notes.md` | Cleaning decisions, warehouse design, analytical views, evidence. |
| `phase5_notes.md` | Kestra flow, idempotency, limitations. |
| `er_diagram.md`, `er_diagram.png` | Warehouse entity relationships. |
| `architecture_phase2.png` | Phase 2 architecture image. |
| `Project_Proposal_CAISO_Demand_Weather.pdf` | The Phase 1 proposal. |
| `evidence/` | Captured quality-check output (pass run and four failure cases). |
