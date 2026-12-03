# Phase 3 Notes: Cleaning, Relational Model, SQL Analytics and Data Quality

How the pipeline fits together is in the [Project Guide](../PROJECT_GUIDE.md); this file records the Phase 3 decisions, the reasons for them and the evidence.

## 1. Scope and coverage

Phase 3 combines cleaning, relational modeling, analytical SQL and automated data quality. The roadmap labels data quality as Phase 4, but the supplied Phase 3 brief includes pre-load and post-load checks, so they were delivered here.

| Brief requirement | Implementation and evidence |
|---|---|
| Clean typed data without changing raw data; handle missing values and duplicates; validate required columns and row counts before loading. | `scripts/clean.py` reads one successful raw batch, converts values to typed columns, preserves missing values, removes exact duplicate rows and rejects conflicting UTC timestamps. `scripts/preload_checks.py` checks columns, types and the raw-to-clean row count before writing. Raw rows stay in `raw_data`. |
| Design relational tables with keys and constraints, and load reproducibly. | `sql/04_schema_dw.sql` defines the dimensions and facts; `sql/05_load_dw.sql` refreshes them in a fixed order with the UTC timestamp as the stable source key. See section 3 and [er_diagram.md](er_diagram.md). |
| Use JOINs and analytical views for the project questions. | `sql/06_views_q1.sql`, `sql/07_views_q2.sql`, `sql/08_views_q3.sql` create six views. Join keys and reasons are in section 4. |
| Run post-load SQL checks and stop on failure. | 19 pre-load checks (`scripts/preload_checks.py`) and 34 post-load checks (`sql/quality_checks.sql` via `scripts/run_quality.py`). The pipeline runs the post-load checks in the same transaction as the warehouse load, rolls back on failure, skips later stages and exits non-zero. |
| Demonstrate passing and failing cases; document rules, counts, schema and behavior. | [DATA_QUALITY.md](../DATA_QUALITY.md), [DEMO.md](DEMO.md), `docs/evidence/quality_pass.txt` and the four `docs/evidence/quality_fail_*.txt` files. Demos: `scripts/demo_preload_fail.py` (in memory) and `scripts/demo_quality_fail.py` (isolated `dw_test`). |

## 2. Cleaning

### Behavior and validation boundary

- The raw schema stores all 35 source columns as `TEXT`; cleaning never updates or deletes them.
- Empty strings become missing values. UTC and local timestamps, numbers, local calendar integers and the strict `True`/`False` fields are parsed into typed values. The local timestamp is converted to `America/Los_Angeles` wall-clock time and checked against the source local hour and the expected UTC offset.
- Existing NULLs are kept; no demand or weather value is invented. Null-share thresholds are enforced by the pre-load and post-load checks.
- Exact duplicate rows are removed. A repeated UTC timestamp with conflicting content is rejected, never silently resolved by picking one row.
- Unparseable values, invalid booleans, invalid required demand and inconsistent timestamps raise errors or fail the pre-load checks. **Invalid values are rejected, not repaired**: no field-specific repair rules are implemented.

### Decisions

The profiling values are from batch `48e7a1d23f5a` (see [phase2_profiling_details.md](phase2_profiling_details.md), section numbers in brackets). The 2026-11-23 cleaning run used batch `095e328d2e34` (`caiso_hourly_20261116T194242Z.csv`).

| Issue found in profiling | Decision | Before -> after |
|---|---|---|
| 35 raw source columns are TEXT | Parse timestamps, numbers, booleans and local calendar integers into typed values in clean staging; raw stays unchanged. | 35 TEXT columns -> typed values ([phase2_notes.md](phase2_notes.md#2-where-and-how-raw-data-is-stored)) |
| Imputation-code NULLs | Keep NULLs; do not infer missing demand from the code field. | 98,397 -> 98,397 NULLs (section 2) |
| `demand_imputed_pudl_mwh` NULLs | Keep NULLs; do not impute in cleaning. | 928 -> 928 NULLs (section 2) |
| `demand_reported_mwh` NULLs | Keep NULLs; do not impute in cleaning. | 426 -> 426 NULLs (section 2) |
| `hdd_65_daily` / `cdd_65_daily` NULLs | Keep NULLs; do not impute in cleaning. | 40 / 40 -> 40 / 40 NULLs (section 2) |
| `hour` differs from the UTC clock but matches the local clock | Treat `hour` as local hour; use the UTC timestamp as the stable time key. | 98,968 UTC-hour mismatches; 0 local-hour mismatches (section 1) |
| `demand_reported_mwh` has a low minimum | Keep the 14 MWh observation and flag it; do not filter it. | 14 MWh vs. 14,372 MWh minimum in the other demand fields (section 5) |
| Duplicate UTC timestamps | Reject conflicting duplicate keys; none were profiled. | 0 duplicate groups (section 1) |
| Partial first/last local dates and DST-length dates | Preserve source coverage; do not pad partial or 23/25-hour dates. | Edge dates: 23 and 17 rows; DST dates: 11 with 23 and 11 with 25 rows (section 4) |
| Imputation and preliminary-weather flags | Keep the flags as metadata; do not treat them as failures. | 571 imputed-demand flags; 1,947 preliminary-weather flags (section 5) |

### Row counts

The 2026-11-23 run read an existing CSV batch, not a new Kaggle download.

| Measure | Before cleaning (raw batch) | After cleaning | Difference |
|---|---:|---:|---:|
| Rows | 98,968 | 98,968 | 0 |

Zero exact duplicate rows were removed.

### Low reported-demand observation

The minimum `demand_reported_mwh` is 14 MWh against 14,372 MWh for the other demand fields. The observation is kept, not filtered. It was queried from clean staging for batch `095e328d2e34`:

| datetime_utc | demand_reported_mwh | demand_mwh | demand_imputed_pudl_mwh | demand_source | demand_imputed_pudl_mwh_imputation_code |
|---|---:|---:|---:|---|---|
| 2019-12-20 00:00:00+00 | 14.0 | 24682.494335687497 | 24682.494335687497 | pudl | local_outlier_low |

```sql
SELECT datetime_utc, demand_reported_mwh, demand_mwh, demand_imputed_pudl_mwh,
       demand_source, demand_imputed_pudl_mwh_imputation_code
FROM clean_data.stg_caiso_clean
WHERE demand_reported_mwh = 14
ORDER BY datetime_utc;
```

## 3. Warehouse design

The warehouse is a star schema. `dim_datetime`, `dim_holiday` and `dim_city` hold reusable descriptions; the fact tables hold numeric measures at explicit grains. This separates grouping attributes from measures and lets the hourly facts share one time dimension.

- `fact_demand` grain: one row per UTC hour (`datetime_id`); `demand_mwh` is required and must be positive.
- `fact_weather_weighted` grain: one row per UTC hour, with population-weighted weather and degree-hour/day measures.
- `fact_city_temperature` grain: one row per UTC hour and city (`datetime_id`, `city_id`). The long shape makes city a key, so per-city joins, grouping and correlation need no seven city-specific columns.
- `dim_datetime.datetime_id` is reproducible: a full refresh assigns `ROW_NUMBER()` ordered by the unique `datetime_utc`, which is also the stable source key. `year`, `month` and `season` come from local time. Seasons are meteorological: winter Dec-Feb, spring Mar-May, summer Jun-Aug, fall Sep-Nov.
- `dim_holiday` is a small lookup of the distinct combinations of the four holiday flags (statutory, observed, California statutory, California observed). `dim_datetime.holiday_id` references it, so every datetime has exactly one classification.
- `dim_city` contains the seven source cities. It has no `population_weight` column because the input provides no city-level weights.
- Foreign keys enforce valid references; primary and unique keys enforce each table's grain. Check constraints bound month, local hour, weekday, demand, cloud cover, radiation and heating/cooling measures.
- Indexes support the holiday and datetime filters and the fact-to-dimension joins, including the city lookup for long-form temperatures.
- The load truncates facts before dimensions and inserts dimensions before facts. The full refresh avoids stale dimensions or mixed batches, and deterministic IDs make a rebuild stable. It runs in the caller's transaction, so a failure rolls back the whole refresh.

The entity relationship diagram is in [er_diagram.md](er_diagram.md) ([PNG](er_diagram.png)).

## 4. Analytical views

The sample results below were queried on 2026-11-23 against batch `095e328d2e34` (98,968 rows, loaded from an existing CSV). The six views returned 21, 21, 1,128, 47, 96 and 7 rows in the order Q1 bins, Q1 slope, Q2 load shape, Q2 dip, Q3 peaks, Q3 correlation.

### Q1: temperature and demand

- `dw.v_q1_demand_by_temp_bin` joins `dw.fact_demand` to `dw.fact_weather_weighted` on `datetime_id`, then `dw.dim_datetime` on the same key. Both facts have one row per datetime, so the joins align each demand value with its weather and canonical time row. Non-NULL `temp_pop_wt_c` values are binned with `FLOOR(temp_pop_wt_c / 2.0) * 2`, and the view reports hours, average demand and sample standard deviation per 2 degC bin.
- `dw.v_q1_demand_slope` reads the binned view, orders bins by lower bound and uses `LAG(avg_demand_mwh)` to report the previous bin's average and the change from it, which shows where demand starts to rise.

First rows of `dw.v_q1_demand_by_temp_bin`:

| temp_bin_c | hours_count | avg_demand_mwh | stddev_demand_mwh |
|---:|---:|---:|---:|
| 2 | 131 | 22849.833522448625 | 1809.5278246254981626941624 |
| 4 | 705 | 22701.634042553191 | 1780.560597683010 |
| 6 | 2296 | 22425.476490671032 | 2137.260735643377172516691471 |
| 8 | 4818 | 22646.941021397257 | 2599.571797385674723181771363 |
| 10 | 7708 | 22942.650016488034 | 2808.615501397326479768884692 |

First rows of `dw.v_q1_demand_slope`:

| temp_bin_c | previous_bin_avg_demand_mwh | demand_increase_from_previous_bin_mwh |
|---:|---:|---:|
| 2 | NULL | NULL |
| 4 | 22849.833522448625 | -148.199479895434 |
| 6 | 22701.634042553191 | -276.157551882159 |
| 8 | 22425.476490671032 | 221.464530726225 |
| 10 | 22646.941021397257 | 295.708995090777 |

Average demand first increases between the 6 and 8 degC bins (+221.465 MWh) and by a further 295.709 MWh in the 10 degC bin. These are descriptive bin-to-bin changes, not a causal estimate.

### Q2: solar and the daily load shape

- `dw.v_q2_load_shape_by_year_season_hour` joins `dw.fact_demand`, `dw.fact_weather_weighted` and `dw.dim_datetime` on `datetime_id`. Each fact has one row per datetime, so the inner joins align demand with its solar and cloud measures; the datetime dimension supplies year, season and local hour.
- `dw.v_q2_midday_dip` uses the same joins. Its value is average demand at local hours 17-19 minus average demand at local hours 11-14; a larger positive value means a deeper midday dip relative to the evening ramp.
- Seasons are the meteorological seasons derived in `dw.dim_datetime` by `sql/05_load_dw.sql`.

First rows of the load-shape view:

| year | season | local_hour | avg_demand_mwh | avg_shortwave_radiation_pop_wt_wm2 | avg_cloud_cover_pop_wt_pct |
|---:|---|---:|---:|---:|---:|
| 2015 | fall | 0 | 26854.472527472527 | 0 | 25.1558511853295586 |
| 2015 | fall | 1 | 24713.826086956522 | 0 | 26.9239876824534399 |
| 2015 | fall | 2 | 23364.395604395604 | 0 | 29.9578563779618531 |
| 2015 | fall | 3 | 22460.362637362637 | 0 | 36.4625962651957566 |
| 2015 | fall | 4 | 21845.538461538462 | 0 | 35.6904750263686385 |

First rows of the midday-dip view:

| year | season | midday_avg_demand_mwh | evening_ramp_avg_demand_mwh | midday_dip_mwh |
|---:|---|---:|---:|---:|
| 2015 | fall | 28004.096153846154 | 31577.589743589744 | 3573.493589743590 |
| 2015 | summer | 31451.802419354839 | 37048.322580645161 | 5596.520161290322 |
| 2015 | winter | 25626.677419354839 | 26935.924731182796 | 1309.247311827957 |
| 2016 | fall | 26895.724957380081 | 29958.019333529819 | 3062.294376149738 |
| 2016 | spring | 25354.347826086957 | 26102.105072463768 | 747.757246376811 |

```sql
SELECT * FROM dw.v_q2_load_shape_by_year_season_hour ORDER BY year, season, local_hour LIMIT 5;
SELECT * FROM dw.v_q2_midday_dip ORDER BY year, season LIMIT 5;
```

### Q3: calendar and cities

**Peak demand by local hour, weekend and holiday.** Joins: `dw.fact_demand` to `dw.dim_datetime` on `datetime_id`, then `dw.dim_datetime` to `dw.dim_holiday` on `holiday_id`. The inner joins assign each demand row its local hour, weekend flag and holiday flag combination through the warehouse keys. `dw.dim_holiday` has no `holiday_date` column and `sql/08_views_q3.sql` uses no left join.

| local_hour | is_weekend | is_holiday | avg_demand_mwh | max_demand_mwh |
|---:|:---:|:---:|---:|---:|
| 0 | false | false | 25526.452179557252 | 40644 |
| 0 | false | true | 23925.767123287671 | 36778 |
| 0 | true | false | 25194.907980826326 | 37080 |
| 0 | true | true | 24260.761904761905 | 31003 |
| 1 | false | false | 24020.594803245007 | 37350 |

**City temperature-demand correlation.** Joins: `dw.fact_city_temperature` to `dw.dim_city` on `city_id` and to `dw.fact_demand` on `datetime_id`. The two facts share the hourly grain and the city dimension supplies the name. The view groups by city and ranks the absolute Pearson correlation.

| city_id | city_name | temperature_demand_corr | correlation_rank |
|---:|---|---:|---:|
| 7 | Fresno | 0.6678662203009749 | 1 |
| 2 | Riverside | 0.643857419414078 | 2 |
| 6 | Sacramento | 0.6410168506026083 | 3 |
| 1 | Los Angeles | 0.6147983765193059 | 4 |
| 3 | San Diego | 0.5899700863232348 | 5 |

## 5. Quality checks and evidence boundaries

- The 19 pre-load checks cover required columns, dtypes, row-count equality, UTC timestamp presence and uniqueness, positive demand, null-share thresholds and calendar/weather ranges. They run before staging is written.
- The 34 post-load checks cover primary-key uniqueness, foreign-key integrity, null thresholds, ranges, presence of the source batch, raw-to-clean-to-warehouse count reconciliation, seven cities and seven city-temperature rows per clean hour. The full rule list is in [DATA_QUALITY.md](../DATA_QUALITY.md).
- A pre-load injected negative demand is exercised in memory, before staging. Post-load failure cases corrupt only `dw_test`, an unconstrained copy, so the real `dw` tables are never modified.
- The stored evidence files come from an isolated two-row warehouse fixture. They demonstrate pass/fail behavior; they are not proof that those captured runs used the 98,968 project rows.

## 6. Verification run (2026-11-23)

`docker compose run --rm clean` completed against the existing raw batch `095e328d2e34`: 98,968 rows before and after cleaning, 19 pre-load and 34 post-load checks passed, and the warehouse held 98,968 datetime, demand and weighted-weather rows plus 692,776 city-temperature rows. All three view scripts were applied and the six views returned rows. The pre-load and post-load negative-demand demos each detected the injected value and exited with code 1; the post-load demo removed `dw_test`, and a follow-up run confirmed the real warehouse still passed all 34 checks. This used an already-ingested batch; no new Kaggle download was performed. The Kestra runs on the real dataset are documented in [phase5_notes.md](phase5_notes.md).
