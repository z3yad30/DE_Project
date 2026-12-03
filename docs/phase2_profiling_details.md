# Phase 2: Detailed Profiling Results

The full output behind [phase2_notes.md](phase2_notes.md), produced by `sql/03_profile_raw.sql`. The ingestion and storage design is in that file and in the [Project Guide](../PROJECT_GUIDE.md). The results below are from the actual query outputs, not estimates.

**Dataset:** `arimancy/caiso-hourly-demand-weather` (Kaggle, CC BY 4.0)
**Profiled batch:** `48e7a1d23f5a` (the most recently ingested batch at the time; failed and skipped attempts add no rows and are not profiled)
**Source file:** `caiso_hourly_20261116T183430Z.csv`
**Total rows:** 98,968
**UTC timestamp coverage:** `2015-07-01 08:00:00+00` through `2026-10-14 23:00:00+00`

## 1. Summary of checks

| Check / observation | Result | Interpretation / Phase 3 action |
|---|---:|---|
| Duplicate non-null `datetime_utc` groups | 0 | Checked; none found. |
| Extra rows from duplicate non-null timestamps | 0 | Checked; none found. |
| Fully identical extra rows (metadata excluded) | 0 | Checked; none found. |
| Conflicting rows sharing a UTC timestamp | 0 | Checked; none found. |
| Duplicate timestamps after parsing | 0 | Checked; none found. |
| Extra spaces at the beginning/end of source values | 0 columns affected | Checked; none found. |
| Invalid numeric representations | 0 | Checked; none found among the profiled numeric columns. |
| Non-integer values in integer-typed source columns | 0 | Checked; none found. |
| Invalid boolean spellings | 0 | Boolean values were `True` / `False`; no other spelling was observed. |
| Numeric out-of-range checks | 0 | No violations for the tested demand, weather, temperature, degree-day, hour, month or day-of-week rules. The temperature range `-10..50 degC` is a screening assumption, not a source-defined limit. |
| `hour` compared with `datetime_local` | 0 mismatches | The `hour` field agrees with the local wall-clock hour. |
| `hour` compared with `datetime_utc` | 98,968 mismatches (100%) | A time-basis difference, not an invalid hour: `hour` matches `datetime_local`, not the UTC clock hour. Document the convention and use the right timestamp basis in transformations. |
| Timestamp format mismatches | 0 | Both timestamp columns matched the tested ISO-like pattern. |
| Values matching the timestamp pattern but failing parsing | 0 | All tested values parsed. |
| Repeated full `datetime_local` values | 0 | Checked; none found. |
| Missing hourly UTC timestamps within the observed range | 0 | All expected hourly timestamps were present. |
| UTC timestamps not aligned to the start of an hour | 0 | Every valid UTC timestamp had minute and second equal to zero. |

## 2. Missing values

Columns with missing values in the raw batch:

| Column | Missing rows | % of 98,968 rows |
|---|---:|---:|
| `demand_imputed_pudl_mwh_imputation_code` | 98,397 | 99.423% |
| `demand_imputed_pudl_mwh` | 928 | 0.938% |
| `demand_reported_mwh` | 426 | 0.430% |
| `cdd_65_daily` | 40 | 0.040% |
| `hdd_65_daily` | 40 | 0.040% |

Missing values are not automatically errors. The imputation-code column is mostly empty, so its NULLs must not be read as missing demand. What Phase 3 did with each is in [phase3_notes.md](phase3_notes.md#decisions).

## 3. Demand source and imputation metadata

`demand_source` distribution:

| Source | Rows |
|---|---:|
| `pudl` | 98,040 |
| `eia_api` | 928 |

`demand_imputed_pudl_mwh_imputation_code` distribution:

| Code | Rows |
|---|---:|
| NULL / blank | 98,397 |
| `missing_value` | 426 |
| `anomalous_region` | 103 |
| `double_delta` | 19 |
| `local_outlier_low` | 19 |
| `single_delta` | 3 |
| `identical_run` | 1 |

The codes mark categories of missing or anomalous demand observations. Their exact definitions come from the dataset documentation, not from the labels. The metadata is preserved in the cleaned layer.

## 4. Time, calendar and daylight saving

- `day_of_week` uses **0 = Monday** through **6 = Sunday**. `is_weekend` is `True` for 5 and 6 and `False` for 0-4.
- All hours 0-23 and all months 1-12 are present.
- The difference `local_wall - utc_wall` has two offsets: `-08:00` for 33,611 rows and `-07:00` for 65,357 rows, which are California standard and daylight time.
- Complete local dates flagged as DST transition days have 23 rows on 11 dates and 25 rows on 11 dates. Complete non-transition dates have 24 rows on 4,100 dates.
- Two edge dates are incomplete: 2015-07-01 has 23 rows and 2026-10-14 has 17 rows; neither is a DST day. They reflect the dataset starting and ending partway through a local day, not internal gaps.
- No full `datetime_local` value repeats. During the fall-back transition a repeated clock hour is still a distinct timestamp because its UTC offset differs.

Use UTC as the stable key for joins, ordering and continuity; keep the local timestamp and the DST indicator for local-calendar analysis. Never compare `hour` with the UTC clock hour.

## 5. Numeric ranges and informational flags

Observed minimum and maximum values:

- `demand_mwh` and `demand_imputed_pudl_mwh`: 14,372 to 51,104.
- `demand_reported_mwh`: 14 to 51,104.
- `cloud_cover_pop_wt_pct`: 0 to 100.
- `shortwave_radiation_pop_wt_wm2`: 0 to 1,045.372.
- `temp_pop_wt_c`: about 2.050 to 42.850 degC.
- City temperature columns: -2.4 to 47.8 degC across the cities.

The minimum reported demand (14 MWh) is far below the minimum of the other demand fields. It is an observation to investigate, not a range violation.

| Flag | Value | Rows | % of rows |
|---|---|---:|---:|
| `demand_is_imputed` | `True` | 571 | 0.577% |
| `demand_is_imputed` | `False` | 98,397 | 99.423% |
| `temp_is_missing` | `True` | 0 | 0.000% |
| `temp_is_missing` | `False` | 98,968 | 100.000% |
| `temp_is_imputed` | `True` | 0 | 0.000% |
| `temp_is_imputed` | `False` | 98,968 | 100.000% |
| `weather_is_preliminary` | `True` | 1,947 | 1.967% |
| `weather_is_preliminary` | `False` | 97,021 | 98.033% |

The flags are informational metadata, not quality failures. They are preserved so analysis can filter or compare imputed demand and preliminary weather.

## 6. Recommended handling (adopted in Phase 3)

1. Keep the raw layer unchanged and create typed columns downstream.
2. Parse UTC and local timestamps into timestamp types; use UTC as the stable hourly key.
3. Keep `hour` as local hour and document `day_of_week` (Monday = 0).
4. Preserve demand source, imputation codes and all quality flags.
5. Investigate the low `demand_reported_mwh` minimum and confirm the imputation-code semantics from the source documentation before any filtering or imputation.
6. Treat the `-10..50 degC` check as a screening assumption only.
7. Do not pad the partial first and last local dates; distinguish dataset boundaries from internal gaps.
