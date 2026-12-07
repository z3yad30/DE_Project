# Live Demo Runbook

One runbook for the whole project, in the order of the pipeline. Each step has the command, what to say, and what you should see. Commands run from the repository root. Concepts and output formats are explained in the [Project Guide](../PROJECT_GUIDE.md); other commands are in [OPERATIONS.md](../OPERATIONS.md).

## Before the demo

- `.env` exists, with working Kaggle credentials and the `SECRET_*` values (`./scripts/make_kestra_secrets.sh`).
- The stack is up and a first flow run has succeeded, so the database already holds data. A demo should not depend on a fresh Kaggle download; `extract` takes between a few seconds and several minutes depending on Kaggle.
- Load the database settings in the terminal you will use: `set -a; . ./.env; set +a`.
- Have Kestra (http://localhost:8085) and pgAdmin (http://localhost:8080) open in browser tabs.

## Start the stack and run the flow

1. **Start everything.** `docker compose up -d`, then `docker compose ps`.
   - *Say:* "PostgreSQL starts first; Kestra waits for its own database, the analytical database and the pipeline image. `ingest` and `clean` are on-demand services."
   - *Expect:* `pg_db` healthy; `pg_admin`, `kestra_db`, `kestra` running. `docker compose ps -a` also shows `pipeline_image_build` as `Exited (0)`, which is correct.

2. **Run the flow.** In Kestra open `de_project` / `caiso_pipeline`, press **Execute**, open the **Gantt** tab.
   - *Say:* "Five tasks run in order in the pipeline container: extract, ingest, clean, load, quality. Each one stops the flow if it fails."
   - *Expect:* all five tasks green plus the `success` log task. Open a task's **Logs** to show `STAGE START` / `STAGE OK`.

3. **Show idempotency.** Run `docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/09_idempotency_counts.sql` and note the output. Execute the flow again, then run the same command again.
   - *Say:* "The second run finds the same SHA-256 in the ingestion log and skips loading; the warehouse is rebuilt from one batch."
   - *Expect:* identical counts and fingerprint (`fact_demand` 98,968 rows, `fact_city_temperature` 692,776, `SUM(demand_mwh)` 2,541,704,550), zero duplicates; `raw_data.ingestion_log` gains one `SKIPPED` row.

4. **Show a failure.** Execute the flow with the input `inject_failure` switched on.
   - *Say:* "This injects a negative demand value in the clean stage. The pre-load check rejects it, the task fails, and everything after it is skipped."
   - *Expect:* `clean` red, `pipeline_failed` runs, `load_warehouse` and `quality_checks` never start. In the `clean` logs: `DQ FAIL [demand_mwh_positive]`. The warehouse still has its previous data (repeat step 3's command to prove it).

5. **Mention the schedule.** The flow has a daily trigger at 06:00 Africa/Cairo (`flows/caiso_pipeline.yaml`).

## Inspect the data

1. **Raw, clean and warehouse counts and keys.** `docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/10_inspect_warehouse.sql` (or open the file in pgAdmin's Query Tool).
   - *Say:* "The latest successful raw batch, clean staging, the datetime dimension and the two hourly facts must have the same row count; city temperature has seven rows per hour."
   - *Expect:* `raw_rows`, `clean_rows`, `dim_datetime_rows`, `fact_demand_rows`, `fact_weather_rows` equal; `dim_city_rows` is 7; `city_temperature_rows` is seven times the clean rows; then the list of primary and foreign keys.

2. **Raw layer and ingestion log.** `docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT status, http_status, rows_fetched, rows_loaded, source_file FROM raw_data.ingestion_log ORDER BY started_at DESC LIMIT 5;"`
   - *Say:* "The raw table keeps the source values as text; the log records every attempt."
   - *Expect:* the latest attempts, `SKIPPED` rows with `rows_loaded = 0` for repeated files.

3. **Raw files.** Kestra runs store them in a Docker volume: `docker run --rm -v raw_files:/d alpine ls -l /d`; command-line runs use `ls -lh data/raw`.
   - *Say:* "The original CSV is preserved untouched; the loader never changes it."
   - *Expect:* `caiso_hourly_<UTC timestamp>.csv` files of about 29 MB (29,076,559 bytes), and `_latest_extract.json` in the volume.

4. **In pgAdmin (optional).** Register the server (host `postgres`, port `5432`, credentials from `.env`) and browse **Schemas -> raw_data -> Tables -> raw_caiso_hourly -> View/Edit Data -> All Rows**. *Say:* "pgAdmin reaches the database by its service name, `postgres`."

## Analytical views

The views are created by every warehouse load. Show each one:

```bash
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT * FROM dw.v_q1_demand_by_temp_bin ORDER BY temp_bin_c LIMIT 5;'
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT * FROM dw.v_q1_demand_slope ORDER BY temp_bin_c LIMIT 5;'
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT * FROM dw.v_q2_load_shape_by_year_season_hour ORDER BY year, season, local_hour LIMIT 5;'
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT * FROM dw.v_q2_midday_dip ORDER BY year, season LIMIT 5;'
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT * FROM dw.v_q3_peak_by_hour_weekend_holiday ORDER BY local_hour LIMIT 5;'
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT * FROM dw.v_q3_city_temp_demand_corr ORDER BY correlation_rank LIMIT 5;'
```

- *Say:* "Q1 bins demand by 2 degC temperature and compares each bin with the previous one. Q2 compares the hourly load shape and measures the midday dip. Q3 groups peaks by hour, weekend and holiday and ranks each city's temperature correlation with demand."
- *Expect:* every query returns rows; the first Q1 rows and the city ranking (Fresno first) are recorded in [cleaning-and-warehouse.md](cleaning-and-warehouse.md#analytical-views).
- In pgAdmin, run these one at a time in the Query Tool and read the **Data Output** tab.

## Quality failures from the command line

These use the pipeline image and never modify the real warehouse.

1. **Full pipeline, command-line version.** `docker compose run --rm --build clean`
   - *Say:* "The command-line runner wraps cleaning, staging and the warehouse rebuild in one transaction. In Kestra, staging commits after pre-load checks, then the warehouse rebuild and post-load checks run in a separate transaction; `quality_checks` independently verifies the committed warehouse."
   - *Expect:* a selected raw batch, equal before/after row counts, all checks `PASS`, `PIPELINE SUMMARY status=SUCCESS`. Running it a second time gives the same counts (a full refresh, not the SHA-256 skip that ingestion uses).

2. **Pre-load failure.**

   ```bash
   set +e
   docker compose run --rm --no-deps clean python scripts/demo_preload_fail.py --case negative_demand
   echo "exit code: $?"
   set -e
   ```

   - *Say:* "Only an in-memory copy of the clean data is corrupted; nothing reaches staging or the warehouse."
   - *Expect:* `demand_mwh_positive` fails, exit code 1.

3. **Post-load failure.** The same, with `scripts/demo_quality_fail.py --case negative_demand`.
   - *Say:* "The demo copies the warehouse into `dw_test`, which has no constraints so defects can be injected, runs the same SQL checks and drops `dw_test` in a `finally` block."
   - *Expect:* the check fails, exit code 1, the log confirms `dw_test` was dropped. Other cases: `duplicate_pk`, `orphan_fk`, `null_spike`. Captured output: `docs/evidence/quality_pass.txt` and `docs/evidence/quality_fail_<case>.txt` (they come from a small isolated test warehouse, not the 98,968-row data).

## Command-line ingestion (optional)

1. **Run it.** `docker compose run --rm ingest`
   - *Say:* "A one-off container downloads the Kaggle archive, extracts the unchanged CSV, fingerprints it and loads new rows into the raw table."
   - *Expect:* on a first load `START batch=...`, `Records fetched: 98968`, `Records loaded into raw_data.raw_caiso_hourly: 98968` and `SUMMARY ... status=SUCCESS http=200 fetched=98968 loaded=98968`. For a file that was already loaded: `SKIP: this exact file was already loaded` and `status=SKIPPED`, exit code 0, and the duplicate download is deleted from `data/raw/`.

2. **Failure.** Clear both credentials for one command:

   ```bash
   set +e
   docker compose run --rm -e KAGGLE_USERNAME= -e KAGGLE_KEY= ingest
   echo "exit code: $?"
   set -e
   ```

   - *Expect:* `FAILED`, `http=None`, exit code 1, and a `FAILED` row in `raw_data.ingestion_log`. This shows failure handling; it is not a 401 demo. Kaggle's public dataset endpoint still answered 200 with a deliberately wrong key, so do not present a 401 unless you see one.

## Dashboard

1. **Open the dashboard.** Open `docs/dashboard/DE_Project_Dashboard.pbix` in Power BI Desktop and press **Refresh** (PostgreSQL at `localhost:5432`).
   - *Say:* "One page per analytical question. Every visual reads a `dw` view, so each number can be reproduced in SQL."
   - *Expect:* 3 pages, KPI cards and charts filled, `year` and `season` slicers working on the Q2 page.
2. **Reconcile one number live.** Run the matching view in psql (see [dashboard.md](dashboard.md)) and compare it with the card.
3. **State the insights.** The findings are in [dashboard.md](dashboard.md).

## Questions you may be asked

**Ingestion and raw layer**

1. *Why keep the raw data?* The CSV is stored unchanged and the loader only appends, so any problem can be traced to the original.
2. *Why are all source columns `TEXT`?* PostgreSQL must not reinterpret the values before the cleaning step; metadata columns have their own types.
3. *Why store a SHA-256?* It identifies identical file content for the skip check.
4. *What is the batch ID for?* It ties rows to one run and its log record.
5. *Why exponential retries, but none for 401, 403, 404?* Temporary connection, timeout and server errors may succeed later; wrong credentials, no access or a wrong slug never will.
6. *What is the exit code for?* 0 for `SUCCESS` or `SKIPPED`, 1 for `FAILED`, so Kestra or a shell can tell.

**Docker**

7. *Why host `postgres`, not `localhost`?* Inside a container `localhost` is the container itself; Compose resolves the service name.
8. *What do the healthcheck and `depends_on` do?* `pg_isready` reports readiness; dependent services wait for a healthy database.
9. *Why copy `requirements.txt` before the code in the Dockerfile?* The dependency layer is reused after code-only changes.
10. *Why does Kestra mount the Docker socket?* So its Docker task runner can start one container per task. It runs as root, which is acceptable locally and not in production.

**Cleaning, model and quality**

11. *How is cleaning different from ingestion?* Ingestion skips identical files by SHA-256; cleaning and the warehouse rebuild from the latest batch on every run.
12. *Why two quality tiers?* Pre-load checks stop bad data before any write; post-load checks verify keys, relationships, ranges and row counts in the warehouse.
13. *What happens when a check fails?* A pre-load failure rolls back staging; a warehouse-load failure rolls back the warehouse refresh. Either stops downstream tasks. If only the independent `quality_checks` task fails, the warehouse has already committed and is not rolled back.
14. *Why does the post-load demo use `dw_test`?* Its copied tables have no constraints, so defects can be injected without touching the real warehouse.
15. *Why one connection for the warehouse load?* Rebuild and validation share one transaction, so a failed check cannot leave a half-refreshed warehouse.

**Orchestration**

16. *How is the pipeline idempotent?* Raw layer: skip by SHA-256 and append-only batches. Kestra refreshes staging and `dw` from the same batch in separate validated transactions; the command-line runner wraps its cleaning, staging and warehouse rebuild in one transaction. Primary keys and checks are a backstop.
17. *Why not `UPSERT`?* The source is one complete file, not a stream of changes; replacing the whole warehouse from one validated batch is simpler and cannot mix old and new rows.
18. *Why a separate `quality_checks` task if `load_warehouse` already checks?* The first is a commit gate; the second independently verifies what is actually committed.
19. *What are the operational limits?* See [orchestration-and-idempotency.md](orchestration-and-idempotency.md#operational-limits): a bad batch blocks later loads, raw history grows, `TRUNCATE` briefly blocks readers, and a failed `extract` is only in Kestra's logs.
