# California Electricity Demand, Weather and Forecasting

This repository contains a local data-engineering project for exploring hourly California electricity demand alongside weather and calendar data. The source is the [CAISO Hourly Demand + Population-Weighted Weather dataset on Kaggle](https://www.kaggle.com/datasets/arimancy/caiso-hourly-demand-weather), published under CC BY 4.0. The documented dataset has 98,968 hourly rows from July 2015 to October 2026, demand data from EIA-930/PUDL and the EIA API, and weather data for seven California cities.

The project downloads and preserves source CSVs, validates and transforms the data into a PostgreSQL warehouse, creates analytical SQL views, and orchestrates the pipeline with Kestra. It also includes a standalone demand-forecasting script and a Power BI dashboard.

## Architecture

```text
Kaggle dataset
      |
      v
Kestra flow: extract -> ingest -> clean + 19 Python checks
      |                         |
      |                         +--> clean_data.stg_caiso_clean
      |                                  |
      +--> raw CSV in Docker volume       v
             |                    warehouse load + 34 SQL checks
             v                           |
        raw_data schema                  v
                                  PostgreSQL dw schema
                                  six analytical views
                                    /           \
                                   v             v
                         forecast_demand.py   Power BI
                                      |
                                      v
                            prediction trainer
                                      |
                                 model_store
                                      |
                                      v
                                Streamlit UI
```

Kestra stores its extracted CSVs in a Docker volume. The optional command-line `ingest` service instead writes to the host folder `data/raw/`. The command-line `clean` service runs the complete clean-and-load pipeline without Kestra.

The Kestra flow runs `extract`, `ingest`, `clean`, `load_warehouse`, and `quality_checks` in order. Model training is opt-in and disabled by default, including on the daily schedule. Either `train_model=true` or `force_retrain=true` enables the trainer; without `force_retrain`, it skips an already-trained raw batch. Training is best-effort: failures and promotion rejections are logged but do not fail the data pipeline. The flow is scheduled daily at 06:00 Africa/Cairo.

## Components

| Component | What it does | Location, URL and login |
|---|---|---|
| `postgres` | Stores raw, clean and warehouse schemas. | Compose service; host port `5432`, database endpoint `localhost:5432`; no browser UI. |
| `pgadmin` | Database browser and SQL query UI. | Compose service; http://localhost:8080. Login: `PGADMIN_EMAIL` / `PGADMIN_PASSWORD` from `.env`. Register the database using host `postgres`, port `5432`, and `POSTGRES_*` credentials. |
| `kestra` | Runs, schedules and exposes the pipeline UI. | Compose service; UI at http://localhost:8085 by default (`KESTRA_PORT` can change it). Login: `KESTRA_ADMIN_EMAIL` / `KESTRA_ADMIN_PASSWORD` from `.env`. |
| `kestra_db` | Stores Kestra metadata, separate from the analytical database. | Compose service; internal only, no published port or UI. |
| `pipeline-image` | Builds `de-pipeline:latest`, the image used by Kestra tasks and one-off Python services; exits after building. | Compose service; no UI or published port. |
| `prediction-image` | Builds `de-prediction:latest`, shared by trainer and Streamlit; exits after building. | Compose service; no UI or published port. |
| `ingest` | Downloads the Kaggle source and loads it to the raw database schema. | Compose service with a profile; run with `docker compose run`. No UI or published port. |
| `clean` | Runs the command-line clean, checks and warehouse load. | Compose service with a profile; run with `docker compose run`. No UI or published port. |
| `train` | Trains/promotes the no-lag prediction model from `dw`; uses the `model_store` volume. | Compose service with the `train` profile; no UI or published port. |
| `app` | Serves the active prediction model in Streamlit; database-free at serving time. | Compose service with the `app` profile; host port `PREDICTION_PORT` (default `8501`), http://localhost:8501. |
| Kestra flow | Orchestrates the data stages, quality gate, opt-in non-blocking model training, force-retrain input and daily schedule. | [flows/caiso_pipeline.yaml](flows/caiso_pipeline.yaml), flow `de_project` / `caiso_pipeline`. |
| Extract and ingest scripts | Download the Kaggle CSV, fingerprint it, load raw rows and record each ingestion attempt. | [extract.py](scripts/extract.py), [ingest.py](scripts/ingest.py), [load_raw.py](scripts/load_raw.py); called by Kestra stages and the Compose ingestion service. |
| Cleaning and quality scripts | Type and clean a batch, run 19 Python pre-load checks and 34 SQL post-load checks, and coordinate the command-line pipeline. | [clean.py](scripts/clean.py), [preload_checks.py](scripts/preload_checks.py), [run_quality.py](scripts/run_quality.py), [run_pipeline.py](scripts/run_pipeline.py), [stages.py](scripts/stages.py). |
| Demo and support scripts | Provide isolated quality-failure demos, shared logging/types, and Kestra secret generation. | [demo_preload_fail.py](scripts/demo_preload_fail.py), [demo_quality_fail.py](scripts/demo_quality_fail.py), [dq_common.py](scripts/dq_common.py), [logging_config.py](scripts/logging_config.py), [make_kestra_secrets.sh](scripts/make_kestra_secrets.sh). |
| Forecast model | Compares an hour/weekend mean baseline with a histogram gradient-boosting regressor; writes metrics, predictions, feature importance and plots. It is standalone, not run by Kestra. | [forecast_demand.py](scripts/forecast_demand.py); reads the warehouse and writes to `forecast_output/`. Requires the additional Python packages listed under “Run everything.” |
| Prediction model and UI | Trains the audited 15-feature v1 model, stores promoted versions in `model_store`, and serves raw-row what-if predictions without a database connection. | [prediction/](prediction/); details and commands in [prediction/README.md](prediction/README.md). |
| SQL resources | Raw schema, warehouse schema/load, six analytical views, quality checks, and manual inspection/profiling queries. | [sql/](sql/). `01_raw_schema.sql`, `04_schema_dw.sql`, `05_load_dw.sql`, `06_views_q1.sql`–`08_views_q3.sql`, and `quality_checks.sql` are run by the pipeline; `02_raw_proof.sql`, `03_profile_raw.sql`, `09_idempotency_counts.sql`, and `10_inspect_warehouse.sql` are manual queries. |
| Power BI dashboard | Three-page dashboard using the six warehouse views. The `.pbix` is a desktop file, not a Compose service. | [DE_Project_Dashboard.pbix](docs/dashboard/DE_Project_Dashboard.pbix). Open in Power BI Desktop; data source is PostgreSQL at `localhost:5432`, database `POSTGRES_DB`, login `POSTGRES_USER` / `POSTGRES_PASSWORD` from `.env`. |

The pipeline image is built from [scripts/Dockerfile](scripts/Dockerfile) and [scripts/requirements.txt](scripts/requirements.txt). The separate prediction image is built from [prediction/Dockerfile](prediction/Dockerfile) and [prediction/requirements.txt](prediction/requirements.txt).

## Run everything

Requirements: Git, Docker with Compose v2, a Kaggle account/API token, Python 3, and Power BI Desktop for the dashboard. The secrets script also requires `openssl`.

1. Clone the repository and create the local environment file:

   ```bash
   git clone https://github.com/z3yad30/DE_Project.git
   cd DE_Project
   cp .env.example .env
   ```

2. Edit `.env`. Set `KAGGLE_USERNAME` and `KAGGLE_KEY`; replace the example values for `POSTGRES_PASSWORD`, `PGADMIN_PASSWORD`, `KESTRA_ADMIN_PASSWORD`, and `KESTRA_DB_PASSWORD`. Keep the credentials private. The Kestra admin password must be at least eight characters and include upper-case, lower-case, and a digit.

3. Generate the base64 Kestra secrets from the plain Kaggle and PostgreSQL values in `.env`:

   ```bash
   ./scripts/make_kestra_secrets.sh
   ```

4. Start the stack and build the pipeline and prediction images:

   ```bash
   docker compose up -d --build
   docker compose ps
   ```

   Wait until `postgres` is healthy and `kestra` is running. The `pipeline_image_build` container exiting with code 0 is expected. `ingest` and `clean` are on-demand services and are not started here.

5. Run the data pipeline. Open http://localhost:8085, sign in with `KESTRA_ADMIN_EMAIL` and `KESTRA_ADMIN_PASSWORD`, open `de_project` / `caiso_pipeline`, and press **Execute**. Leave both inputs false for a normal run; no model is created on a fresh setup. `force_retrain=true` runs training regardless of `train_model`; otherwise, set `train_model=true` to train new raw batches.

   | `train_model` | `force_retrain` | Same raw batch already trained | New raw batch |
   |---|---|---|---|
   | `false` | `false` | No training | No training |
   | `true` | `false` | Skip and log | Train |
   | `true` | `true` | Train | Train |
   | `false` | `true` | Train | Train |

   When the trainer runs, it may log `TRAIN SKIPPED` and exit successfully; a green task indicates the command succeeded, not necessarily that it fit a model. Training failures and promotion rejections are visible in task logs but do not fail the data pipeline. The promotion gate still decides whether a trained model is published. Alternatively, train manually with `docker compose --profile train run --rm train`. The task is conditionally skipped when both inputs are false.

   After a model has been promoted (or a manual training run passes the gate), start the UI:

   ```bash
   docker compose --profile app up -d app
   ```

   Open http://localhost:8501 (or the configured `PREDICTION_PORT`). The app reads the active artifact from the shared `model_store` volume and does not connect to PostgreSQL. See [prediction/README.md](prediction/README.md) for standalone training, serving, and artifact details.

6. To demonstrate failure handling, execute the same flow with input `inject_failure` set to `true`. The `clean` task runs the pre-load negative-demand demo and fails; the error handler logs the failure and downstream load/check tasks do not run. The equivalent standalone demonstration is:

   ```bash
   docker compose run --rm clean python scripts/demo_preload_fail.py --case negative_demand
   ```

   This demonstration intentionally exits with code 1 and does not write the injected value to staging or the warehouse.

7. Verify the warehouse. Run these commands from the repository root; the first loads the `.env` variables into the shell:

   ```bash
   set -a; . ./.env; set +a
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/10_inspect_warehouse.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/09_idempotency_counts.sql
   ```

   The inspection query compares the latest successful raw batch, staging and warehouse counts. The idempotency query reports counts, duplicate checks and a content fingerprint. The documented real dataset has 98,968 hourly rows and 692,776 city-temperature rows; counts can change if the source dataset changes.

8. Run the standalone forecast. Its dependencies are not all in `scripts/requirements.txt`, so install the listed pipeline requirements plus the forecast-specific packages in a virtual environment:

   ```bash
   python3 -m venv .venv
   . .venv/bin/activate
   python -m pip install -r scripts/requirements.txt python-dotenv matplotlib numpy scikit-learn
   set -a; . ./.env; set +a
   python scripts/forecast_demand.py
   ```

   It requires `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`. `POSTGRES_HOST` defaults to `localhost` and `POSTGRES_PORT` to `5432`. The warehouse must already be loaded. Output is created under `forecast_output/` in the current directory.

9. Open `docs/dashboard/DE_Project_Dashboard.pbix` in Power BI Desktop. If needed, use **Transform data → Data source settings** to set server `localhost:5432`, database from `POSTGRES_DB`, and credentials from `POSTGRES_USER` / `POSTGRES_PASSWORD`; then refresh. Power BI Desktop is separate from the Docker stack.

### Optional command-line pipeline

These are alternatives to running the full flow in Kestra:

```bash
docker compose run --rm ingest
docker compose run --rm --build clean
```

The first runs extraction and ingestion, writing CSV files under `data/raw/`. The second runs the full command-line clean, preload checks, staging refresh, warehouse load and post-load checks.

## Troubleshooting

- Kaggle returns 401, 403 or 404: check `KAGGLE_USERNAME`, `KAGGLE_KEY`, `KAGGLE_DATASET`, and dataset access in `.env`.
- Kestra reports a missing or empty secret: rerun `./scripts/make_kestra_secrets.sh`, then `docker compose up -d --force-recreate kestra`.
- PostgreSQL connection is refused: wait for `postgres` to become healthy. Use `postgres` as the host from containers and `localhost` from host tools.
- Power BI prompts for a PostgreSQL provider: install the prompted provider and restart Power BI Desktop.

For detailed command-specific fixes, see [OPERATIONS.md](OPERATIONS.md#5-troubleshooting).

## Analytical questions

1. How does temperature relate to hourly demand, and where does demand begin to rise quickly?
2. How does the daily load shape and midday demand dip vary by year and season, and how do solar radiation and cloud cover relate?
3. How do hour, weekends and holidays relate to demand peaks, and which of seven city temperatures has the strongest demand correlation?

## Data model

- `raw_data.raw_caiso_hourly` preserves source columns as text; `raw_data.ingestion_log` records ingestion attempts.
- `clean_data.stg_caiso_clean` holds the typed, validated staging batch.
- `dw` contains `dim_datetime`, `dim_holiday`, `dim_city`, `fact_demand`, `fact_weather_weighted`, and `fact_city_temperature`.
- The six analytical views are created from the warehouse tables by the pipeline. See the [ER diagram](docs/er_diagram.md) and [cleaning and warehouse notes](docs/cleaning-and-warehouse.md).

## Idempotency and data quality

Ingestion compares a CSV’s SHA-256 with successful ingestion history. An unchanged file is logged as `SKIPPED` instead of being loaded again. Cleaning selects the latest successful batch; the warehouse is rebuilt from that batch in a transaction. The post-load checks gate the warehouse commit, and Kestra runs them again against the committed warehouse in a separate task. Model training is disabled by default, including for daily schedule runs. When either input enables the trainer, it records the last processed successful raw batch: `train_model=true, force_retrain=false` skips an already-processed batch, while `force_retrain=true` trains regardless of the previous batch marker and regardless of `train_model`. The promotion gate still applies to every trained candidate. A fresh setup has no model until a training run is requested and passes promotion. Training failures and promotion rejections do not fail the data pipeline.

The pipeline runs 19 Python pre-load checks and 34 SQL post-load checks. They cover required columns and types, row counts, timestamps, demand and weather ranges, null thresholds, keys, foreign keys, and raw-to-warehouse reconciliation. Failure handling and thresholds are documented in [DATA_QUALITY.md](DATA_QUALITY.md).

## Repository layout

```text
.
├── .dockerignore
├── .env.example
├── .gitattributes
├── .gitignore
├── data/raw/                 Local raw CSVs from command-line ingestion (ignored by Git)
├── docs/
│   ├── evidence/              Quality evidence and Kestra execution screenshots
│   ├── dashboard/              Power BI dashboard, presentation and screenshots
│   ├── DEMO.md                Live demonstration runbook
│   ├── Project_Proposal_CAISO_Demand_Weather.pdf
│   ├── er_diagram.md
│   ├── er_diagram.png
│   ├── ingestion-and-profiling.md
│   ├── profiling-results.md
│   ├── cleaning-and-warehouse.md
│   ├── orchestration-and-idempotency.md
│   └── dashboard.md
├── flows/caiso_pipeline.yaml  Kestra pipeline
├── scripts/                   Pipeline, quality, demo and forecast scripts
├── prediction/                Feature contract, trainer, Streamlit app and docs
├── sql/                       Schemas, warehouse load, views and checks
├── docker-compose.yml
├── DATA_QUALITY.md
├── OPERATIONS.md
└── PROJECT_GUIDE.md
```

`data/` and `.env` are ignored local files; a fresh clone does not include them. `docs/logs/`, when present locally, is also ignored.

## Documentation

- [Project guide](PROJECT_GUIDE.md): architecture, stages, configuration and file inventory.
- [Operations reference](OPERATIONS.md): commands, SQL inspection and troubleshooting.
- [Data quality](DATA_QUALITY.md): rules, thresholds and failure behavior.
- [Demo runbook](docs/DEMO.md): walkthrough and demonstrations.
- [Ingestion and raw data profiling](docs/ingestion-and-profiling.md) and [detailed profiling results](docs/profiling-results.md).
- [Cleaning, warehouse and analytical view notes](docs/cleaning-and-warehouse.md).
- [Kestra orchestration and idempotency notes](docs/orchestration-and-idempotency.md).
- [Dashboard, reconciliation and findings](docs/dashboard.md).
- [Prediction model and UI](prediction/README.md).

## Team

| Name | GitHub |
|---|---|
| Hisham Wael Hosny | [hosnywael123-netizen](https://github.com/hosnywael123-netizen) |
| Zeyad Mohamed | [z3yad30](https://github.com/z3yad30) |
| Mohamed Mostafa | [BLNose](https://github.com/BLNose) |
| Basel Tamer Fathy | [basselltamerr14](https://github.com/basselltamerr14) |
| Fatma Shrief | [Fatma-Shrief-219](https://github.com/Fatma-Shrief-219) |

## AI usage

AI assistants (Claude and ChatGPT) were used to help write and debug parts of the code, SQL, and documentation. The team reviewed and checked the reported results and is responsible for understanding the implementation.

## Security

Keep credentials in the local `.env`, which is git-ignored; `.env.example` contains placeholders. Kestra secrets are base64-encoded, not encrypted. The local Kestra container runs as root and has the Docker socket mounted so its Docker task runner can start task containers. These choices are for a local course project, not a production deployment.
