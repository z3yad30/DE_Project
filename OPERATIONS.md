# Operations Reference

Commands and fixes. For what the project is and how it works, read the [Project Guide](PROJECT_GUIDE.md); for the first run, follow [Run everything](README.md#run-everything).

**Contents:** [1. Before you start](#1-before-you-start) | [2. Command reference](#2-command-reference) | [3. Inspect the data](#3-inspect-the-data) | [4. Re-runs and manual loads](#4-re-runs-and-manual-loads) | [5. Troubleshooting](#5-troubleshooting)

## 1. Before you start

Run every command from the repository root. The `psql` commands need the database settings from `.env` in your shell; load them once per terminal:

```bash
set -a; . ./.env; set +a
```

`docker compose exec -T` turns off the terminal so a SQL file can be redirected into `psql`. To keep the examples short, define a helper (optional):

```bash
psql_db() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"; }
# usage: psql_db < sql/09_idempotency_counts.sql      or      psql_db -c 'SELECT 1'
```

## 2. Command reference

### Stack

| Command | What it does |
|---|---|
| `docker compose up -d` | Starts `postgres`, `pgadmin`, `kestra_db` and `kestra`, and builds the pipeline and prediction images (their `*-image` services then exit). |
| `docker compose up -d --build` | Same, rebuilding both images first. Use after changing pipeline/prediction code, SQL or dependency files. |
| `docker compose ps` / `ps -a` | Running containers / all containers, including exited `pipeline_image_build` and `prediction_image_build`. |
| `docker compose up -d --force-recreate kestra` | Restarts Kestra so it re-reads `flows/` and the `SECRET_*` values. |
| `docker compose logs -f kestra` | Follows a service's logs (replace `kestra` with `postgres`, `pgadmin`, ...). Stop with Ctrl+C. |
| `docker compose --profile train run --rm train` | Manually trains and attempts promotion against `dw`. |
| `docker compose --profile train run --rm train python train.py --force-retrain true` | Manually forces a training attempt for the latest successful raw batch; promotion gate still applies. |
| `docker compose --profile app up -d app` | Starts the Streamlit UI at `http://localhost:8501` by default; change the host port with `PREDICTION_PORT`. |
| `docker compose logs -f app` | Follows Streamlit logs. |
| `docker run --rm -v model_store:/models alpine ls -lah /models` | Lists active pointer, training marker, and versioned artifacts in the shared model volume. |
| `docker compose down` | Removes containers and the network; keeps volumes and `data/raw/`. |
| `docker compose down -v` | **Also deletes the named volumes: the analytical database, pgAdmin and Kestra state, plus prediction model artifacts in `model_store`.** Only when you want a blank start. |

### Pipeline from the command line

| Command | What it does | Success looks like |
|---|---|---|
| `docker compose run --rm ingest` | Extract + ingest in one container. | `SUMMARY ... status=SUCCESS` or `status=SKIPPED`. |
| `docker compose run --rm --build clean` | Clean, pre-load checks, staging, warehouse, views, post-load checks in one transaction. Build first. | `DQ PASS` lines and `PIPELINE SUMMARY status=SUCCESS`. A failure rolls back and exits 1. |
| `docker compose run --rm clean` | Same, without rebuilding. | Same. |
| `docker compose run --rm clean python scripts/stages.py <stage>` | One stage (`clean`, `load`, `quality`), exactly as Kestra runs it. | `STAGE OK`, or `STAGE FAILED` with the error. |

`extract` and `ingest` also need the raw folder and the Kaggle variables, so use `docker compose run --rm ingest` for them. To run the whole flow, use Kestra (see [Run everything](README.md#run-everything)).

### Prediction model and UI

Model training in Kestra is manual/opt-in through flow inputs. Both
`train_model` and `force_retrain` default to false, including on the daily
schedule. A fresh setup has no active model until a requested or manual
training run passes the promotion gate.

| `train_model` | `force_retrain` | Result |
|---|---|---|
| `false` | `false` | No training. |
| `true` | `false` | Train a new raw batch; skip and log if it was already processed. |
| `true` | `true` | Train, even if the latest raw batch was already processed. |
| `false` | `true` | Train, even though `train_model` is false. |

The training task runs when either input is true. `force_retrain=true` always
starts a training attempt; the promotion gate still decides whether the
candidate becomes active. With `force_retrain=false`, the skip marker includes
both promoted and rejected attempts, and active model metadata also detects an
already-trained batch. A promotion rejection leaves `current.json` unchanged.
Training is best-effort and does not fail the data pipeline. The versioned
artifacts and pointers live in the
named Docker volume `model_store` (physical volume name is explicitly
`model_store`), shared by Kestra's Docker task runner and Compose services.

To train new batches, execute the flow with `train_model=true`. To force
training on any batch, set `force_retrain=true`, whether or not
`train_model` is true. To train without executing the data flow:

```bash
docker compose --profile train run --rm train
```

Start the app once a model has been promoted:

```bash
docker compose --profile app up -d app
curl -fsS http://localhost:8501/_stcore/health
```

Use the UI to upload an original-format Kaggle CSV or enter one raw row. The
serving process reads the current model from the mounted volume and does not
access PostgreSQL. To inspect the mounted files, use the `docker run` command
in the Stack table above. For model schema, promotion settings, and prediction
input details, see [prediction/README.md](prediction/README.md).

### Quality checks and failure demos

| Command | What it does | Success looks like |
|---|---|---|
| `docker compose run --rm clean python scripts/run_quality.py` | The 34 SQL checks on the current `dw`, without cleaning. | One line per check, `DQ SUMMARY`. |
| `docker compose run --rm clean python scripts/demo_preload_fail.py --case negative_demand` | Injects negative demand into an in-memory copy and runs the pre-load checks. | `demand_mwh_positive` fails, exit 1, nothing is written. |
| `docker compose run --rm clean python scripts/demo_quality_fail.py --case negative_demand` | Copies `dw` to `dw_test`, corrupts the copy, runs the SQL checks, drops `dw_test`. | The check fails, exit 1, `dw` is untouched. |

Other cases: `--case duplicate_pk`, `orphan_fk`, `null_spike` (post-load); `--help` lists the pre-load cases. The rules are in [DATA_QUALITY.md](DATA_QUALITY.md).

### SQL scripts

Run each with `psql_db < sql/<file>` (helper above) or the full `docker compose exec -T postgres psql ... < sql/<file>`.

| File | Purpose |
|---|---|
| `02_raw_proof.sql` | Raw layer: totals, sample rows, batches, recent log rows, column types. Read-only. |
| `03_profile_raw.sql` | Profiles the latest raw batch (see [profiling results](docs/profiling-results.md)). Read-only. |
| `06_views_q1.sql`, `07_views_q2.sql`, `08_views_q3.sql` | (Re)create the six analytical views. The pipeline already does this on every load; run them by hand only after changing a view. |
| `09_idempotency_counts.sql` | Table counts, duplicate checks and a content fingerprint. Run before and after a re-run to prove nothing changed. |
| `10_inspect_warehouse.sql` | Raw, clean and warehouse row counts for the latest batch, and the warehouse primary and foreign keys. |

## 3. Inspect the data

**With `psql`** (interactive):

```bash
docker compose exec postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

```sql
\dt raw_data.*
\dt dw.*
SELECT count(*) FROM raw_data.raw_caiso_hourly;
SELECT * FROM raw_data.ingestion_log ORDER BY started_at DESC LIMIT 5;
SELECT * FROM dw.v_q3_city_temp_demand_corr ORDER BY correlation_rank;
```

Exit with `\q`.

**With pgAdmin** (http://localhost:8080, log in with `PGADMIN_EMAIL` / `PGADMIN_PASSWORD`):

1. Right-click **Servers -> Register -> Server**; give it any name.
2. On **Connection** enter host `postgres` (the Compose service name; `localhost` would mean the pgAdmin container itself), port `5432`, and `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` from `.env`.
3. Browse **Databases -> your database -> Schemas -> raw_data / clean_data / dw -> Tables**; right-click a table and choose **View/Edit Data -> All Rows**.
4. To run SQL, open **Tools -> Query Tool** on that database, paste the contents of a file such as `sql/10_inspect_warehouse.sql` and press F5. A `CREATE VIEW` message only confirms creation; query the view to see rows. `sql/quality_checks.sql` has placeholders for the Python runner and does not run in pgAdmin; use `scripts/run_quality.py`.

**Raw CSV files.** Command-line runs write to `./data/raw/`. Kestra runs write to the Docker volume `raw_files`:

```bash
ls -lh data/raw
docker run --rm -v raw_files:/d alpine ls -l /d
```

## 4. Re-runs and manual loads

Running the pipeline again on unchanged data is safe: ingestion logs `SKIPPED`, deletes the redundant download when an identical copy is already in the raw folder, and the warehouse is rebuilt to identical counts. Model training skips that latest successful raw batch unless forced. Kestra raw files live in the `raw_files` named Docker volume used directly by its task runner; it is not declared as a Compose-managed persistent volume. In contrast, `model_store` is explicitly declared in Compose with physical name `model_store`, so Kestra's Docker task runner, the training service, and the app mount the exact same volume. Command-line ingestion files live under `data/raw/`. See [orchestration and idempotency](docs/orchestration-and-idempotency.md#idempotency-mechanism).

Two things bypass that protection, on purpose:

- **Manual loader:** `docker compose run --rm ingest python scripts/load_raw.py /data/raw/<file>.csv` skips the SHA-256 check and appends the file again with batch ID `manual-test` and no log row. Loading the same 98,968-row file twice gives 197,936 raw rows. Use it for tests only.
- **Clearing the raw layer:** to remove all raw rows and the ingestion history, run in `psql`:

  ```sql
  TRUNCATE raw_data.raw_caiso_hourly;
  DELETE FROM raw_data.ingestion_log;
  ```

  CSV files are not deleted, and `clean_data` and `dw` keep their data. The next full run (Kestra, or `ingest` then `clean`) loads the file again as a new batch; running `clean` alone fails because no successful raw batch exists.

## 5. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Missing Kaggle credentials. Set KAGGLE_USERNAME and KAGGLE_KEY...` | Fill both in `.env`. The run is logged as `FAILED` with exit code 1 and no HTTP status. For Kestra also re-run `./scripts/make_kestra_secrets.sh` and `docker compose up -d --force-recreate kestra`. |
| `Kaggle rejected credentials (401)` | Check the key under Kaggle **Settings -> API**. Note: the public dataset may still download with a wrong key, so a bad key is not a reliable way to produce a 401. |
| Wrong dataset slug or no access | Check `KAGGLE_DATASET`. Kaggle answered 403 (not 404) for an invalid slug; the code fails immediately on both. |
| Kestra says a secret is missing or empty | The `SECRET_*` lines in `.env` are empty or stale. Run `./scripts/make_kestra_secrets.sh`, then `docker compose up -d --force-recreate kestra`. |
| A change in `flows/caiso_pipeline.yaml` has no effect | Kestra loads flows at startup. Run `docker compose up -d --force-recreate kestra`. |
| A change in a script or SQL file has no effect | The files are copied into the image, not mounted. Run `docker compose up -d --build` (or `docker compose build` before `run`). |
| `postgres` is not healthy yet | Wait and check `docker compose ps`. Dependent services start only after the healthcheck passes. |
| `Connection refused` to PostgreSQL | From a container, the host is `postgres`, never `localhost`. Check `POSTGRES_HOST`. |
| Host port 5432, 8080, 8085 or 8501 already in use | Another program uses it. Stop it, or change the host-side port in `docker-compose.yml` (`KESTRA_PORT` or `PREDICTION_PORT` in `.env`). |
| New database credentials in `.env` are ignored | PostgreSQL applies them only when it creates an empty data directory. Either revert them or reset with `docker compose down -v` (this deletes the data). |
| Files in `data/raw/` belong to root | Containers created them. Fix with `sudo chown -R $USER data`. |
| `pipeline_image_build` shows `Exited (0)` | Normal; it only builds the image. |
| `prediction_image_build` shows `Exited (0)` | Normal; it only builds the prediction image. |
| There is no `train_model` task in a flow execution | Expected when both inputs are false (the default, also used by the schedule). |
| `train_model` task is green but logs `TRAIN SKIPPED` | The command succeeded but did not fit a model: the batch already had a training outcome. Set `force_retrain=true` to train again; the promotion gate still applies. |
| `train_model` fails or reports `TRAIN REJECTED` but the flow succeeds | Expected best-effort behavior. Inspect task logs and `model_store`; a rejected candidate does not change `current.json`. |
| Streamlit says there is no active model | Expected on a fresh setup until an opted-in or manual training run passes promotion, or the app cannot see the shared volume. Run/inspect training and verify `model_store`. |
| Windows: line-ending warnings, or bind mounts not found | Use WSL and keep the checkout in the Linux filesystem (for example `~/DE_Project`). Run `git config --global core.autocrlf input`. |
