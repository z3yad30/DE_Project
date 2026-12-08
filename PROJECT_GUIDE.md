# Project Guide

This guide describes the current project architecture, components, data model and outputs. For the copy-and-run setup sequence, see the [README](README.md#run-everything). Use [OPERATIONS.md](OPERATIONS.md) for individual commands, [DATA_QUALITY.md](DATA_QUALITY.md) for validation rules, and [docs/DEMO.md](docs/DEMO.md) for a presentation walkthrough.

## Concepts

| Term | Meaning in this project |
|---|---|
| Service | A container definition in Docker Compose, such as `postgres` or `kestra`. |
| Flow, task, execution | In Kestra, the YAML flow defines tasks; an execution is one run of the flow. |
| Trigger, input | A trigger starts a flow on a schedule. `inject_failure` selects a failure demonstration; `train_model` enables new-batch training and `force_retrain` forces training regardless of batch history or the other input. |
| Schema | A namespace in PostgreSQL: `raw_data`, `clean_data`, or `dw`. |
| Batch | Rows loaded from one source CSV, identified by `_batch_id`. |
| Grain | The entity represented by a row, such as one UTC hour or one UTC hour in one city. |
| Transaction | A group of database changes committed together or rolled back together. |
| Idempotency | Re-running on unchanged input produces the same analytical result without appending duplicate raw rows. |

The source is the [CAISO Hourly Demand + Population-Weighted Weather dataset](https://www.kaggle.com/datasets/arimancy/caiso-hourly-demand-weather), documented as 98,968 hourly rows from July 2015 to October 2026. Demand combines EIA-930/PUDL data with a recent EIA API tail; weather data covers seven California cities.

## Architecture

```text
Kaggle dataset
      |
      v
Kestra: extract -> ingest -> clean -> load_warehouse -> quality_checks -> success
                                                  \-> optional train_model
      |                  |        |           |
      |                  |        |           +--> rebuild dw and six views
      |                  |        +--> clean_data.stg_caiso_clean
      |                  +--> raw_data.raw_caiso_hourly + ingestion_log
      +--> original CSV in named Docker volume raw_files
                                     |
                       PostgreSQL raw_data / clean_data / dw
                                     |
                           six analytical SQL views
                              /                 \
                             v                   v
                 forecast_demand.py           Power BI
                                      |
                                      v
                           prediction trainer
                                      |
                                 model_store
                                      |
                                      v
                                Streamlit
```

Kestra launches data-pipeline tasks in a `de-pipeline:latest` container and
the `train_model` task in `de-prediction:latest`, on the Compose network.
Extracted files use the Docker volume `raw_files`; the optional command-line
ingestion service instead bind-mounts the host `data/raw/` directory. The clean
stage commits staging after pre-load validation. The warehouse load runs its
refresh and post-load checks in a transaction; a failed check rolls back that
warehouse refresh. Kestra then verifies the committed warehouse in a separate
`quality_checks` task.

The flow is scheduled daily at 06:00 Africa/Cairo and limits concurrent executions to one queued run. The schedule explicitly sets `train_model=false` and `force_retrain=false`; normal executions also default to no model training. The conditional task follows `quality_checks` and runs when either input is true. It is best-effort: failure or promotion rejection is logged but does not fail the data pipeline. Without force, it skips a raw batch already processed; forced attempts still pass through the promotion gate.

## Services

| Service | Purpose | Port / URL |
|---|---|---|
| `postgres` (`pg_db`) | Analytical PostgreSQL database for the three data schemas. | Host port `5432`; database endpoint `localhost:5432`; no browser UI. |
| `pgadmin` (`pg_admin`) | Browser-based database administration. | `8080:80`; http://localhost:8080. Login: `PGADMIN_EMAIL` / `PGADMIN_PASSWORD`. Register PostgreSQL with host `postgres`, port `5432`, and `POSTGRES_*` credentials. |
| `pipeline-image` (`pipeline_image_build`) | Builds the Python/SQL image used by pipeline tasks, then exits. | No port or UI. |
| `prediction-image` (`prediction_image_build`) | Builds the prediction image used by training and Streamlit, then exits. | No port or UI. |
| `ingest` | On-demand extraction and raw ingestion; writes CSVs to `./data/raw`. | No port or UI; Compose profile service. |
| `clean` | On-demand command-line clean, checks, staging and warehouse pipeline. | No port or UI; Compose profile service. |
| `train` | On-demand model training and promotion, reading `dw` and writing artifacts to `model_store`. | No port or UI; Compose `train` profile. |
| `app` | Streamlit UI for raw-row demand predictions; serving has no database connection. | Host port `PREDICTION_PORT` (default `8501`); Compose `app` profile. |
| `kestra_db` | Internal PostgreSQL store for Kestra metadata. | No published port or UI. |
| `kestra` | Workflow UI, scheduler and task orchestration. | Host port `KESTRA_PORT` (default `8085`); http://localhost:8085 by default. Login: `KESTRA_ADMIN_EMAIL` / `KESTRA_ADMIN_PASSWORD`. |

`docker compose up` starts PostgreSQL, pgAdmin, Kestra and its metadata database, and builds both pipeline and prediction images. The profile services `ingest`, `clean`, `train` and `app` run only when requested. The Kestra container runs as root and mounts the Docker socket so its Docker task runner can start task containers; this local-project configuration is not intended for production.

## Pipeline stages

The flow is [flows/caiso_pipeline.yaml](flows/caiso_pipeline.yaml). The stage entry point is [scripts/stages.py](scripts/stages.py).

### Extract

[scripts/extract.py](scripts/extract.py) downloads the Kaggle dataset using `KAGGLE_USERNAME`, `KAGGLE_KEY`, and `KAGGLE_DATASET`. It requires exactly one CSV in the ZIP, preserves the CSV contents, writes a UTC-timestamped filename, and calculates SHA-256 and file-size metadata. In a Kestra run, [stages.py](scripts/stages.py) also writes `_latest_extract.json` to the shared raw volume.

Connection errors, timeouts and HTTP 5xx responses are retried up to `MAX_RETRIES`; HTTP 401, 403 and 404 fail immediately. A failed extraction is visible in Kestra logs but is not written to `raw_data.ingestion_log`.

### Ingest

[scripts/ingest.py](scripts/ingest.py) and [scripts/load_raw.py](scripts/load_raw.py) create the raw schema using [sql/01_raw_schema.sql](sql/01_raw_schema.sql), validate the CSV header, load source values as text, compare fetched and loaded row counts, and record the attempt.

An ingestion attempt is marked `SUCCESS`, `SKIPPED`, or `FAILED`. A successful prior load with the same SHA-256 causes a skip instead of another raw append. The ingestion history records the skip; if an identical CSV is still in the same raw folder, the redundant download is removed.

### Clean

[scripts/clean.py](scripts/clean.py) selects the latest successful batch with raw rows, parses the timestamps, numbers, integers and booleans, preserves missing values, removes exact duplicate rows, and rejects conflicting UTC timestamps. It converts local timestamps to California wall time and checks them against local hour and expected UTC offsets.

[scripts/preload_checks.py](scripts/preload_checks.py) runs 19 checks for required columns, expected types, row counts, timestamp validity, demand, null shares and value ranges. The flow writes the typed rows to `clean_data.stg_caiso_clean` only after all checks pass. Existing nulls are retained; invalid values are rejected rather than repaired.

### Load warehouse

[scripts/run_pipeline.py](scripts/run_pipeline.py) executes [sql/04_schema_dw.sql](sql/04_schema_dw.sql), [sql/05_load_dw.sql](sql/05_load_dw.sql), and the three view files [sql/06_views_q1.sql](sql/06_views_q1.sql), [sql/07_views_q2.sql](sql/07_views_q2.sql), and [sql/08_views_q3.sql). The load truncates and rebuilds the warehouse from staging, then runs the 34 checks in [sql/quality_checks.sql](sql/quality_checks.sql) using [scripts/run_quality.py](scripts/run_quality.py). It commits only if the checks pass.

The Compose `clean` service runs this full pipeline through `run_pipeline.py`. Kestra separates cleaning and warehouse loading into distinct tasks: staging is committed by `clean`, and the warehouse refresh is a separate transaction in `load_warehouse`.

### Quality checks

Kestra's `quality_checks` task reruns the same 34 SQL checks against the committed warehouse. A failed check exits nonzero and marks the execution as failed. Rules and thresholds are in [DATA_QUALITY.md](DATA_QUALITY.md).

### Prediction model

The separate `prediction/` module uses the audited no-lag v1 feature contract
in [prediction/docs/feature_decisions.md](prediction/docs/feature_decisions.md).
Training is manual: it runs in Kestra when either `train_model=true` or
`force_retrain=true`, or through the Compose `train` service. With both inputs
false, the task is skipped. `train_model=true, force_retrain=false` trains a
new batch and skips an already-processed one. `force_retrain=true` trains
regardless of `train_model` or batch history. The promotion gate still decides
whether a candidate becomes active. A fresh setup has no model until a
requested or manual training run passes promotion. Training reads the
warehouse only after the data quality gate passes and uses the named Compose
volume `model_store`, also mounted by the Streamlit app. Promotion rejections
and training failures are visible in Kestra but do not invalidate the data
pipeline. See [prediction/README.md](prediction/README.md) for commands,
artifact retention and gate details.

### Failure demonstrations

The flow input `inject_failure` makes `clean` run [scripts/demo_preload_fail.py](scripts/demo_preload_fail.py) against an in-memory copy, injecting negative demand. It demonstrates a failed task without modifying staging or the warehouse. [scripts/demo_quality_fail.py](scripts/demo_quality_fail.py) demonstrates post-load failures on a temporary `dw_test` copy, leaving `dw` untouched.

## Data model and analytical views

| Schema / table | Grain and role |
|---|---|
| `raw_data.raw_caiso_hourly` | Source CSV row in a batch; 35 source columns stored as text plus batch metadata. |
| `raw_data.ingestion_log` | One ingestion attempt, including status, row counts, SHA-256 and error details. |
| `clean_data.stg_caiso_clean` | One typed row per UTC hour; `datetime_utc` is the primary key. |
| `dw.dim_datetime` | One UTC hour with local calendar attributes and a holiday reference. |
| `dw.dim_holiday` | One distinct combination of the four holiday flags. |
| `dw.dim_city` | One row for each of the seven modeled cities. |
| `dw.fact_demand` | One row per UTC hour, containing demand and source/imputation metadata. |
| `dw.fact_weather_weighted` | One row per UTC hour, containing population-weighted weather and degree measures. |
| `dw.fact_city_temperature` | One row per UTC hour and city; seven rows per hour. |

The six views in schema `dw` answer the analytical questions:

1. Demand by two-degree Celsius temperature bin and change from the previous bin.
2. Hourly load shape by year, meteorological season and local hour; midday dip as evening-ramp average minus midday average.
3. Peak demand by local hour, weekend and holiday; city-temperature/demand correlation ranked by absolute correlation.

Keys, constraints and the relationship diagram are in [sql/04_schema_dw.sql](sql/04_schema_dw.sql) and [docs/er_diagram.md](docs/er_diagram.md). Query examples and observed results are in [docs/cleaning-and-warehouse.md](docs/cleaning-and-warehouse.md).

## Forecasting model

[scripts/forecast_demand.py](scripts/forecast_demand.py) is a standalone analysis script, not a Kestra task. It queries demand, calendar and weather data from the `dw` schema. It compares an hour/weekend mean baseline with `HistGradientBoostingRegressor`, using data before 2024 for training and 2024 onward for testing. It reports MAE, MAPE and R² and computes permutation feature importance.

The script writes `metrics.csv`, `predictions.csv`, `feature_importance.csv`, `actual_vs_predicted_hot_week.png`, and `feature_importance.png` under `forecast_output/` relative to the current working directory. Besides [scripts/requirements.txt](scripts/requirements.txt), it needs `python-dotenv`, `matplotlib`, `numpy`, and `scikit-learn`; the exact installation and invocation are in the [README](README.md#run-everything).

It reads `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`; `POSTGRES_HOST` defaults to `localhost` and `POSTGRES_PORT` to `5432`. It calls `load_dotenv()` and expects to be run from the project root to find `.env`.

## Dashboard

[docs/dashboard/DE_Project_Dashboard.pbix](docs/dashboard/DE_Project_Dashboard.pbix) is a Power BI Desktop file with three pages. It reads the six `dw` views. The accompanying [presentation](docs/dashboard/DE_Project_Presentation.pptx) and [screenshots](docs/dashboard/screenshots/) are in the same directory.

Power BI Desktop connects to PostgreSQL at `localhost:5432`, using `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` from `.env`. The dashboard uses Import mode; refresh it after a warehouse load. Power BI Desktop is not part of Docker Compose. Connection setup and reconciliation values are in [docs/dashboard.md](docs/dashboard.md).

## How to read the outputs

| Output | Meaning |
|---|---|
| `SUMMARY ... status=SUCCESS` / `SKIPPED` / `FAILED` | Ingestion result; a skip means the CSV hash was already successfully loaded. |
| `STAGE START`, `STAGE OK`, `STAGE FAILED` | Per-stage execution status in Kestra task logs or a standalone stage run. |
| `CLEAN rows_raw=... rows_clean=...` | Number of rows before and after cleaning, plus duplicate-removal count. |
| `DQ PASS [name]` / `DQ FAIL [name]` | A data-quality check result. The failed count/details follow the check name. |
| `LOAD OK dw committed ...` | Warehouse transaction committed and row counts were read. |
| `QUALITY OK checks_passed=34` | The committed warehouse passed the independent post-load check task. |
| `TRAIN SKIPPED ...` | The trainer exited successfully without fitting because the latest successful raw batch was already processed; set `force_retrain=true` to train again. |
| `TRAIN PROMOTED ...` / `TRAIN REJECTED ...` | Candidate model passed or failed the promotion gate. |
| Kestra Gantt | Green tasks succeeded; a failed task is red and downstream tasks do not start. |
| `sql/10_inspect_warehouse.sql` output | Latest successful raw-batch, staging and warehouse row counts, followed by key definitions. |
| `sql/09_idempotency_counts.sql` output | Table counts, duplicate checks, warehouse fingerprint and ingestion history. |
| `forecast_output/` | Forecast metrics, test predictions, feature importance data and two plots. |

Use [OPERATIONS.md](OPERATIONS.md) for inspection commands and [docs/DEMO.md](docs/DEMO.md) for a guided demonstration.

## Configuration

Copy [.env.example](.env.example) to `.env`; `.env` is ignored by Git.

| Variable(s) | Use |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Analytical PostgreSQL initialization and clients. |
| `PGADMIN_EMAIL`, `PGADMIN_PASSWORD` | pgAdmin login. |
| `KAGGLE_USERNAME`, `KAGGLE_KEY`, `KAGGLE_DATASET` | Kaggle download credentials and dataset slug. |
| `MAX_RETRIES`, `RAW_DIR` | Retry count and raw-file location for command-line runs; Compose sets container paths where needed. |
| `KESTRA_ADMIN_EMAIL`, `KESTRA_ADMIN_PASSWORD` | Kestra UI basic-auth login. |
| `KESTRA_DB_PASSWORD`, `KESTRA_PORT`, `KESTRA_IMAGE` | Kestra metadata DB password, published UI port, and optional image override. Compose defaults to a pinned image digest. |
| `SECRET_KAGGLE_USERNAME`, `SECRET_KAGGLE_KEY`, `SECRET_POSTGRES_PASSWORD` | Base64 values generated by `scripts/make_kestra_secrets.sh`, exposed to flow tasks through Kestra's `secret()` function. |
| `PIPELINE_NETWORK` | Optional Compose network name shared with Kestra task containers. |
| `PREDICTION_PORT` | Host port for the Streamlit app; defaults to `8501`. |

Kestra reads the environment and flow files at startup. After changing flow files or generated secrets, recreate the Kestra service with `docker compose up -d --force-recreate kestra`.

## File inventory

```text
.
├── .dockerignore
├── .env.example
├── .gitattributes
├── .gitignore
├── DATA_QUALITY.md
├── OPERATIONS.md
├── PROJECT_GUIDE.md
├── README.md
├── docker-compose.yml
├── flows/
│   └── caiso_pipeline.yaml
├── prediction/
│   ├── Dockerfile
│   ├── features.py
│   ├── train.py
│   ├── app.py
│   ├── docs/feature_decisions.md
│   └── README.md
├── scripts/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── clean.py
│   ├── demo_preload_fail.py
│   ├── demo_quality_fail.py
│   ├── dq_common.py
│   ├── extract.py
│   ├── forecast_demand.py
│   ├── ingest.py
│   ├── load_raw.py
│   ├── logging_config.py
│   ├── make_kestra_secrets.sh
│   ├── preload_checks.py
│   ├── run_pipeline.py
│   ├── run_quality.py
│   └── stages.py
├── sql/
│   ├── 01_raw_schema.sql
│   ├── 02_raw_proof.sql
│   ├── 03_profile_raw.sql
│   ├── 04_schema_dw.sql
│   ├── 05_load_dw.sql
│   ├── 06_views_q1.sql
│   ├── 07_views_q2.sql
│   ├── 08_views_q3.sql
│   ├── 09_idempotency_counts.sql
│   ├── 10_inspect_warehouse.sql
│   └── quality_checks.sql
└── docs/
    ├── DEMO.md
    ├── Project_Proposal_CAISO_Demand_Weather.pdf
    ├── cleaning-and-warehouse.md
    ├── dashboard.md
    ├── er_diagram.md
    ├── er_diagram.png
    ├── ingestion-and-profiling.md
    ├── orchestration-and-idempotency.md
    ├── profiling-results.md
    ├── evidence/
    └── dashboard/
        ├── DE_Project_Dashboard.pbix
        ├── DE_Project_Presentation.pptx
        └── screenshots/
```

The `data/` directory, `.env`, `docs/logs/`, forecast outputs, and model artifacts in `model_store` are runtime data, not source-controlled project inputs.
