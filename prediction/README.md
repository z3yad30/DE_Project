# Demand prediction

The `prediction/` module trains and serves the audited v1, no-lag hourly
`demand_mwh` model. Its feature list, raw-input contract, evidence, and
selection rationale are specified in
[docs/feature_decisions.md](docs/feature_decisions.md). The Streamlit serving
process uses only the supplied raw row and the saved model; it does not read
`.env` or connect to PostgreSQL.

## Run training

Start the project stack and build both images:

```bash
docker compose up -d --build
```

Training is manual/opt-in. A fresh setup has no active model until a training
run is explicitly requested and passes the promotion gate.

To train manually from the latest warehouse contents:

```bash
docker compose --profile train run --rm train
```

The service reads PostgreSQL settings from `.env` and overrides
`POSTGRES_HOST=postgres` for container networking. It uses the chronological
cutoff `2024-01-01` by default, trains one preprocessing/regression pipeline,
evaluates against the hour/weekend-mean baseline, and applies the promotion
gate. A rejected candidate exits non-zero with a clear message; its task logs
are visible in Kestra, but do not fail the data pipeline.

In Kestra, model training is disabled by default (including on the daily
schedule). The flow inputs have these behaviors:

| `train_model` | `force_retrain` | Result |
|---|---|---|
| `false` | `false` | No training. |
| `true` | `false` | Train a new raw batch; skip and log if it was already processed. |
| `true` | `true` | Train, even if the latest raw batch was already processed. |
| `false` | `true` | Train, even though `train_model` is false. |

The task runs if either input is true. Set `train_model=true` to train new
batches without forcing repeats. `force_retrain=true` always starts training,
regardless of `train_model` or batch history. The promotion gate still decides
whether the candidate becomes active. The flow task is best-effort: a failure
or promotion rejection is logged but does not fail the data pipeline.

To force a manual CLI attempt on a batch already processed:

```bash
docker compose --profile train run --rm train python train.py --force-retrain true
```

Training settings can be overridden with CLI flags or environment variables:
`TRAIN_CUTOFF` (or `--cutoff`), `PROMOTION_MIN_BASELINE_IMPROVEMENT` (or
`--min-baseline-improvement`), `PROMOTION_CURRENT_MODEL_TOLERANCE` (or
`--current-model-tolerance`), and `MODEL_KEEP_VERSIONS` (or
`--keep-versions`). Defaults are a 1% minimum improvement over baseline, no
more than 1% regression against the current model on the same holdout, and
five retained versions.

## Kestra integration and idempotency

The optional `train_model` task runs after `quality_checks` when either
`train_model` or `force_retrain` is true. It uses
`de-prediction:latest`, the `pipeline_net` network, PostgreSQL credentials from
Kestra's existing environment/secret pattern, and `/models`. The task is
`allowFailure: true`: training errors and promotion rejection are logged, but
do not fail successful data ingestion, warehouse loading, or quality checks.

Training selects the latest successful raw batch that has raw rows, matching
the cleaning and quality-check batch-selection semantics. It records the
outcome in `/models/last_training.json` and the raw batch ID in promoted-model
metadata and `current.json`. On an opted-in run, a subsequent run skips an
already-completed batch (including a promotion rejection) and logs
`TRAIN SKIPPED`. `force_retrain=true` bypasses this check even when
`train_model=false`. Active-model metadata is also used to recognize a
promoted batch if the separate marker was not written. Forced training still
applies the promotion gate.

The Docker volume `model_store` is explicitly declared in Compose with
physical name `model_store`. Kestra's Docker task runner mounts that exact
volume, as do the Compose `train` and `app` services. The existing `raw_files`
volume is different: Kestra's task runner mounts it directly, and Compose does
not declare it as a managed persistent volume. This prediction integration
does not change raw-file handling. **Do not use `docker compose down -v` unless
you intend to delete model artifacts as well as database state.**

## Run the Streamlit UI

Once `model_store/current.json` points to a promoted model:

```bash
docker compose --profile app up -d app
```

Open [http://localhost:8501](http://localhost:8501). The host port defaults
to `8501`; set `PREDICTION_PORT` in `.env` to use another host port. Verify
readiness with:

```bash
curl -fsS http://localhost:8501/_stcore/health
```

The UI supports an original-format Kaggle CSV upload for batch predictions or
a form for one raw row. It validates with `features.validate_raw`, transforms
only through `features.transform_raw`, and displays predicted demand, a result
table, a batch chart, and a CSV download. If uploaded rows contain actual
`demand_mwh`, it also reports error metrics. See the feature decision spec for
the required raw fields and validation ranges. The app displays a clear
no-active-model message if no promoted model exists.

## Model files and promotion

Artifacts are stored in the mounted `/models` directory:

- `model_<UTC timestamp>.joblib`: versioned fitted preprocessing/model pipeline.
- `model_<UTC timestamp>.json`: feature list, date ranges, row counts, overall,
  peak-hour and hottest-day metrics, baseline metrics, hyperparameters,
  dependency versions, raw batch ID, and promotion decision.
- `current.json`: atomically replaced pointer to the active model and metadata.
- `last_training.json`: latest completed batch and outcome, used for skipping
  unchanged training work.

Files are written atomically. A candidate is promoted only if its held-out
overall MAE improves on the baseline by the configured margin and is not worse
than the incumbent beyond the configured tolerance. A failed gate leaves
`current.json` unchanged. The trainer keeps the newest configured number of
versions and preserves the active version.

To inspect volume contents:

```bash
docker run --rm -v model_store:/models alpine ls -lah /models
```

To run focused tests:

```bash
docker compose --profile train run --rm train python -m unittest discover -s tests -v
```
