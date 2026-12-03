# California Electricity Demand & Weather Pipeline

An end-to-end data pipeline that downloads hourly California (CAISO) electricity demand and weather data, cleans and validates it, stores it in a PostgreSQL star schema, and runs the whole workflow on a schedule with Kestra.

**Dataset:** [CAISO Hourly Demand + Population-Weighted Weather](https://www.kaggle.com/datasets/arimancy/caiso-hourly-demand-weather) (Kaggle, CC BY 4.0). 98,968 hourly rows, July 2015 to October 2026: demand from EIA-930 plus ERA5 weather for 7 California cities.

## How it works

```text
Kaggle CSV -> extract -> ingest -> clean -> load_warehouse -> quality_checks
                           |         |            |                 |
                       raw_data   clean_data       dw          SQL post-load
                      (raw copy)  (staging)   (star schema)       checks
```

| Stage | What it does |
|---|---|
| `extract` | Downloads the dataset from Kaggle and keeps the original CSV, untouched, in timestamped raw storage. |
| `ingest` | Loads the CSV into `raw_data.raw_caiso_hourly` and records every attempt in `raw_data.ingestion_log`. A file whose SHA-256 was already loaded is skipped. |
| `clean` | Cleans the latest successful raw batch and runs 19 pre-load checks (Python). Nothing is written if a check fails. |
| `load_warehouse` | Rebuilds the star schema (`dw`) and the analytical views in one transaction and runs 34 SQL post-load checks. It commits only if all of them pass. |
| `quality_checks` | Re-runs the SQL checks against what is actually committed in `dw`. |

If any stage fails, the later stages do not run and the warehouse keeps its last good data. Details: [DATA_QUALITY.md](DATA_QUALITY.md).

## Services

All services are defined in `docker-compose.yml`.

| Service | Purpose | Where |
|---|---|---|
| `postgres` | Analytical database (raw, clean and warehouse schemas) | `localhost:5432` |
| `pgadmin` | Database browser | http://localhost:8080 |
| `kestra` | Workflow orchestration (UI, scheduler, flow runner) | http://localhost:8085 |
| `kestra_db` | Kestra's own metadata database | internal |
| `pipeline-image` | Builds the `de-pipeline:latest` image that every Kestra task runs in, then exits | internal |
| `ingest`, `clean` | Optional one-off jobs for running a stage without Kestra | on demand |

## Run it

You need Docker with Compose v2, Git, and a Kaggle account with an API token (Kaggle **Settings -> API**).

```bash
git clone https://github.com/z3yad30/DE_Project.git
cd DE_Project
cp .env.example .env              # then set KAGGLE_USERNAME and KAGGLE_KEY (and change the passwords)
./scripts/make_kestra_secrets.sh  # writes the base64 SECRET_* values Kestra reads
docker compose up -d --build
```

Then open http://localhost:8085, sign in with `KESTRA_ADMIN_EMAIL` / `KESTRA_ADMIN_PASSWORD` from `.env`, open flow `de_project` / `caiso_pipeline` and press **Execute**. The flow also runs by itself every day at 06:00 (Africa/Cairo).

- **Failure demo:** execute the flow with the input `inject_failure = true`. The `clean` task fails, `pipeline_failed` runs, and `load_warehouse` and `quality_checks` are not executed.
- **Without Kestra:** `docker compose run --rm ingest` and `docker compose run --rm --build clean` run ingestion and the clean/load/check pipeline from the command line.
- **After editing a file in `flows/` or the `SECRET_*` values:** run `docker compose up -d --force-recreate kestra`.

## Check the result

```bash
set -a; . ./.env; set +a
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/09_idempotency_counts.sql
```

On the real dataset this prints 98,968 rows in `fact_demand`, 98,968 x 7 cities = 692,776 rows in `fact_city_temperature`, and zero duplicates. Run the flow again and the numbers do not change; `raw_data.ingestion_log` only gains a `SKIPPED` row. You can also browse the data in pgAdmin (register a server with host `postgres`, port `5432`, and the credentials from `.env`).

## Dashboard

A 3-page Power BI dashboard (one page per analytical question) reads the six `dw` views. File: `docs/phase6/DE_Project_Dashboard.pbix`; slides: `docs/phase6/DE_Project_Presentation.pptx`; screenshots: `docs/phase6/ScreenShots/`. To open it, install Power BI Desktop (Windows), connect to PostgreSQL at `localhost:5432` with the credentials from `.env` and refresh. Details and key findings: [docs/phase6_notes.md](docs/phase6_notes.md).

- Follow [Run the dashboard on your own machine](docs/phase6_notes.md#run-the-dashboard-on-your-own-machine) for clone setup and data-load verification.
- The guide covers the Power BI PostgreSQL connection, refresh, and troubleshooting.
- Run its reconciliation SQL and compare the results with the linked reconciliation table.

## Analytical questions

1. **Temperature effect:** how does temperature affect hourly demand, and at what temperature does demand start to rise fast?
2. **Solar and the daily load shape:** how has the midday demand dip changed from 2015 to 2026 in each season, and how do sunshine and cloud cover relate to it?
3. **Calendar and cities:** how do hour of day, weekends and holidays affect peak demand, and which of the 7 cities' temperatures explains demand best?

The six views that answer them are in `sql/06_views_q1.sql`, `sql/07_views_q2.sql` and `sql/08_views_q3.sql`.

## Data model

- `raw_data`: untouched source values as text, plus batch metadata (`raw_caiso_hourly`, `ingestion_log`).
- `clean_data`: typed, validated staging table (`stg_caiso_clean`).
- `dw`: star schema with `dim_datetime`, `dim_city`, `dim_holiday`, `fact_demand`, `fact_weather_weighted` and `fact_city_temperature`. See `docs/er_diagram.md`.

## Re-running is safe (idempotency)

- **Raw layer:** a file whose SHA-256 was already loaded is logged as `SKIPPED`, and the duplicate download is deleted when an identical copy is already in the raw folder. A genuinely new file is appended as a new batch.
- **Warehouse:** staging and `dw` are rebuilt with `TRUNCATE` + `INSERT` from exactly one batch inside one transaction, so the result does not depend on how many times the flow ran.
- **Constraints and checks:** primary keys and the post-load checks fail the run if a duplicate ever appears.

The full explanation and the measured evidence are in [docs/phase5_notes.md](docs/phase5_notes.md).

## Repository layout

```text
flows/      Kestra flow (caiso_pipeline.yaml)
scripts/    Python: extract, ingest, clean, quality checks, stage runner, Dockerfile
sql/        Schemas, warehouse load, analytical views, quality checks
docs/       Phase notes, demo runbook, ER diagram, architecture image, evidence
docs/phase6/  Power BI dashboard (.pbix), presentation, dashboard screenshots
docker-compose.yml, .env.example
```

## More documentation

- [PROJECT_GUIDE.md](PROJECT_GUIDE.md): start here to understand the project: concepts, architecture, services, every pipeline stage, data model, how to read the output, file inventory.
- [OPERATIONS.md](OPERATIONS.md): command reference, ways to inspect the data, troubleshooting.
- [docs/DEMO.md](docs/DEMO.md): live-demo runbook and likely questions.
- [DATA_QUALITY.md](DATA_QUALITY.md): validation rules, thresholds and failure handling.
- [docs/phase2_notes.md](docs/phase2_notes.md) and [docs/phase2_profiling_details.md](docs/phase2_profiling_details.md): ingestion and raw-data profiling findings.
- [docs/phase3_notes.md](docs/phase3_notes.md): cleaning decisions, warehouse design, analytical views.
- [docs/phase5_notes.md](docs/phase5_notes.md): Kestra flow, idempotency, limitations.
- [docs/phase6_notes.md](docs/phase6_notes.md): dashboard, insights, reconciliation, final checklist.

## Project status

| Phase | Scope | Status |
|---|---|---|
| 1 | Proposal, dataset, Docker + PostgreSQL + pgAdmin | Done |
| 2 | Ingestion and raw storage | Done |
| 3 | Cleaning, star schema, SQL views | Done |
| 4 | Data quality checks | Done (delivered with Phase 3) |
| 5 | Kestra orchestration and idempotency | Done: flow run on the real dataset, failure demo and idempotent re-run verified. Kestra UI screenshots still to be added. |
| 6 | Dashboard, final documentation, demo | Done: Power BI dashboard (3 pages), slides and notes in `docs/phase6/`, see [docs/phase6_notes.md](docs/phase6_notes.md) |

The architecture image `docs/architecture_phase2.png` shows the Phase 2 implementation; see `docs/phase6_notes.md` for the final-diagram item.

## Team

| Name | Contributions (Phases 1-3; add Phases 4-6) |
|---|---|
| Hisham Wael Hosny | Dataset description and data dictionary, raw data profiling, pre-load checks, Q2 views |
| Zeyad Mohamed | Docker and Compose setup (PostgreSQL, pgAdmin), GitHub repo, pipeline runner, Q1 views, README |
| Mohamed Mostafa | Architecture diagram, logging and ingest entry point, post-load SQL checks, failure demos, `DATA_QUALITY.md` |
| Basel Tamer Fathy | Star-schema design, raw schema and loader, warehouse DDL and load SQL, ER diagram |
| Fatma Shrief | Dataset selection, proposal and analytical questions, Kaggle extraction, Python cleaning module, Q3 views |

## AI usage

AI assistants (Claude, ChatGPT) were used to help write and debug parts of the code, SQL and documentation. The team ran and checked the results reported here, and every member is expected to be able to explain the architecture and the design decisions.

## Security

Credentials live only in the local `.env`, which is git-ignored; `.env.example` contains placeholders. Kestra secrets are base64-encoded, not encrypted, and the Kestra container runs as root with the Docker socket mounted so it can start task containers. That is acceptable for a local course project, not for production.
