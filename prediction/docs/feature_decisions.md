# Demand model feature decisions

This is the feature contract for the future `prediction/features.py`. The evidence is from the fully executed [`01_feature_selection.ipynb`](../notebooks/01_feature_selection.ipynb), which reads the local `dw` warehouse without modifying it.

## Prediction-time contract

**Serving must not access the database.** The app must not load `.env` or connect to PostgreSQL. The `.env` credentials and `localhost:5432` endpoint are for this analysis notebook only.

The app accepts a raw input row containing these **REQUIRED raw columns**:

- `datetime_local`
- `is_holiday_statutory`, `is_holiday_observed`, `is_holiday_ca_statutory`, `is_holiday_ca_observed`
- `is_dst_transition_day`
- `temp_pop_wt_c`, `shortwave_radiation_pop_wt_wm2`, `cloud_cover_pop_wt_pct`
- `temp_c_los_angeles`, `temp_c_riverside`, `temp_c_san_diego`, `temp_c_san_francisco`, `temp_c_san_jose`, `temp_c_sacramento`, `temp_c_fresno`

The **OPTIONAL/ignored columns** are all other original-row fields, including `datetime_utc`, all demand-derived columns (`demand_mwh`, `demand_reported_mwh`, `demand_imputed_pudl_mwh`, `demand_imputed_pudl_mwh_imputation_code`, `demand_is_imputed`, `demand_source`), `temp_pop_wt_f`, `temp_is_missing`, `temp_is_imputed`, `is_weekend`, `hdh_65`, `cdh_65`, `hdd_65_daily`, `cdd_65_daily`, and `weather_is_preliminary`. The raw `hour`, `day_of_week`, and `month` columns are optional validation-only fields, not model inputs: derive local hour, weekday (Monday=0), and month from `datetime_local`; when those raw columns are present, validate them against the derived values and do not use them as the source of truth.

The notebook verified that the local CSV header matches the source columns in `raw_data.raw_caiso_hourly`. It follows [`scripts/clean.py`](../../scripts/clean.py) for timestamp parsing: respect the source offset and convert `datetime_local` to California local wall time. The notebook reads PostgreSQL from the host using `.env` credentials at `localhost:5432`; this is analysis-only. UTC is used for ordering and lag calculation, not as a serving input.

## Raw input validation ranges

Required weather fields must be present, numeric, and finite. Validate weighted and city temperatures within `-10..50°C`, using the repository's documented screening assumption (not a source-defined physical limit). Require `shortwave_radiation_pop_wt_wm2 >= 0` with no upper bound, and `cloud_cover_pop_wt_pct` within `0..100%`, matching the existing warehouse quality checks. Boolean flags accept only strict `True`/`False` values.

## Selected feature vector

Use the following fields in this order. The city-temperature features are seven separate values; the table below gives their stable names and raw source columns.

| Model feature | Raw CSV source | Transformation |
|---|---|---|
| `hour` | `datetime_local` | Derive local hour, 0-23. If raw `hour` is present, validate it against this value. |
| `day_of_week` | `datetime_local` | Derive local weekday, Monday=0 through Sunday=6. If raw `day_of_week` is present, validate it. |
| `month` | `datetime_local` | Derive local month, 1-12. If raw `month` is present, validate it. |
| `is_holiday` | `is_holiday_statutory`, `is_holiday_observed`, `is_holiday_ca_statutory`, `is_holiday_ca_observed` | Boolean OR of all four source flags, represented as 0/1. |
| `is_dst_transition_day` | `is_dst_transition_day` | Source boolean represented as 0/1. |
| `temp_pop_wt_c` | `temp_pop_wt_c` | Numeric weighted temperature in Celsius. |
| `shortwave_radiation_pop_wt_wm2` | `shortwave_radiation_pop_wt_wm2` | Numeric population-weighted shortwave radiation. |
| `cloud_cover_pop_wt_pct` | `cloud_cover_pop_wt_pct` | Numeric population-weighted cloud cover percentage. |
| `temp_c_los_angeles` | `temp_c_los_angeles` | Numeric Los Angeles temperature. |
| `temp_c_riverside` | `temp_c_riverside` | Numeric Riverside temperature. |
| `temp_c_san_diego` | `temp_c_san_diego` | Numeric San Diego temperature. |
| `temp_c_san_francisco` | `temp_c_san_francisco` | Numeric San Francisco temperature. |
| `temp_c_san_jose` | `temp_c_san_jose` | Numeric San Jose temperature. |
| `temp_c_sacramento` | `temp_c_sacramento` | Numeric Sacramento temperature. |
| `temp_c_fresno` | `temp_c_fresno` | Numeric Fresno temperature. |

The seven city values correspond to `dw.fact_city_temperature.temp_c`, pivoted by the static city-name mapping in `dw.dim_city`. At serving time, read the seven named raw fields directly; do not require a warehouse join or city IDs.

`datetime_local` is parsed for local-time validation and calendar derivation, but is not itself passed as a raw string. The selected vector deliberately omits a year trend. `is_weekend` is kept for the required hour+weekend baseline only; in the model feature vector it is redundant with `day_of_week`.

## Exhaustive warehouse-column decisions

The inventory contains 40 columns across the six `dw` tables. “Keep” can mean a source component or derivation input; only the 15 named values above are the model vector.

| Source column | Raw-row derivation / role | Decision | Reason |
|---|---|---|---|
| `dw.dim_holiday.holiday_id` | Warehouse lookup key | Drop | Generated key; unavailable from a raw row. |
| `dw.dim_holiday.is_holiday_statutory` | Raw `is_holiday_statutory` | Keep as `is_holiday` input | OR with the other three holiday flags. |
| `dw.dim_holiday.is_holiday_observed` | Raw `is_holiday_observed` | Keep as `is_holiday` input | OR with the other three holiday flags. |
| `dw.dim_holiday.is_holiday_ca_statutory` | Raw `is_holiday_ca_statutory` | Keep as `is_holiday` input | OR with the other three holiday flags. |
| `dw.dim_holiday.is_holiday_ca_observed` | Raw `is_holiday_ca_observed` | Keep as `is_holiday` input | OR with the other three holiday flags. |
| `dw.dim_datetime.datetime_id` | Warehouse surrogate key | Drop | Generated during warehouse load. |
| `dw.dim_datetime.datetime_utc` | Raw `datetime_utc` | Drop as predictor | Use for chronology/lag calculation only. |
| `dw.dim_datetime.datetime_local` | Raw `datetime_local`, parsed to California local wall time | Keep as derivation input | Needed for local timestamp validation and split control, not a string feature. |
| `dw.dim_datetime.year` | Derive from raw `datetime_local` | Drop as predictor | Used for split control only; omit year trend. |
| `dw.dim_datetime.month` | Derive from raw `datetime_local`; validate optional `month` | Keep as `month` | Calendar feature; timestamp is the source of truth. |
| `dw.dim_datetime.season` | Derive from month | Drop | Redundant with month. |
| `dw.dim_datetime.hour` | Derive from raw `datetime_local`; validate optional `hour` | Keep as `hour` | Local hour; timestamp is the source of truth. |
| `dw.dim_datetime.day_of_week` | Derive from raw `datetime_local`; validate optional `day_of_week` | Keep as `day_of_week` | Calendar feature; Monday=0. |
| `dw.dim_datetime.is_weekend` | Raw `is_weekend`, also derivable from weekday | Drop from model; baseline only | Duplicate calendar information. |
| `dw.dim_datetime.is_dst_transition_day` | Raw `is_dst_transition_day` | Keep | Inference-available calendar flag. |
| `dw.dim_datetime.holiday_id` | Warehouse lookup key | Drop | Generated key; use raw holiday flags instead. |
| `dw.dim_city.city_id` | Static city lookup | Drop as predictor | Mapping metadata only. |
| `dw.dim_city.city_name` | Static city lookup | Drop as predictor | Maps long-form city temperatures to the seven raw source fields. |
| `dw.fact_demand.datetime_id` | Warehouse join key | Drop | Join only; use raw timestamps when needed. |
| `dw.fact_demand.demand_mwh` | Raw `demand_mwh` | Target only | Prediction label; never an input. |
| `dw.fact_demand.demand_reported_mwh` | Raw `demand_reported_mwh` | Drop | Demand value associated with the target; leakage risk. |
| `dw.fact_demand.demand_imputed_pudl_mwh` | Raw `demand_imputed_pudl_mwh` | Drop | Target imputation result; leakage. |
| `dw.fact_demand.demand_imputed_pudl_mwh_imputation_code` | Raw imputation code | Drop | Target-imputation metadata; leakage. |
| `dw.fact_demand.demand_is_imputed` | Raw `demand_is_imputed` | Drop as predictor | Target-quality flag; use only for analysis/training comparison. |
| `dw.fact_demand.demand_source` | Raw `demand_source` | Drop | Demand provenance can reveal how the target was produced. |
| `dw.fact_weather_weighted.datetime_id` | Warehouse join key | Drop | Join only. |
| `dw.fact_weather_weighted.temp_pop_wt_c` | Raw `temp_pop_wt_c` | Keep | Weighted temperature; supported by temperature plots and ablation. |
| `dw.fact_weather_weighted.temp_pop_wt_f` | Raw `temp_pop_wt_f` | Drop | Fahrenheit is a unit conversion of the kept Celsius field. |
| `dw.fact_weather_weighted.shortwave_radiation_pop_wt_wm2` | Raw field of the same name | Keep | Solar signal; supported by weather plot and grouped ablation. |
| `dw.fact_weather_weighted.cloud_cover_pop_wt_pct` | Raw field of the same name | Keep | Weather signal; supported by weather plot and grouped ablation. |
| `dw.fact_weather_weighted.hdh_65` | Raw `hdh_65` | Drop | Temperature-derived degree-hours; redundant with weighted Celsius temperature. |
| `dw.fact_weather_weighted.cdh_65` | Raw `cdh_65` | Drop | Temperature-derived degree-hours; redundant with weighted Celsius temperature. |
| `dw.fact_weather_weighted.hdd_65_daily` | Raw `hdd_65_daily` | Drop | Daily aggregates include information from later hours of the day. |
| `dw.fact_weather_weighted.cdd_65_daily` | Raw `cdd_65_daily` | Drop | Daily aggregates include information from later hours of the day. |
| `dw.fact_weather_weighted.weather_is_preliminary` | Raw `weather_is_preliminary` | Drop as predictor | Quality metadata; inventory/monitor only. |
| `dw.fact_weather_weighted.temp_is_missing` | Raw `temp_is_missing` | Drop as predictor | Quality metadata; inventory/monitor only. |
| `dw.fact_weather_weighted.temp_is_imputed` | Raw `temp_is_imputed` | Drop as predictor | Quality metadata; inventory/monitor only. |
| `dw.fact_city_temperature.datetime_id` | Warehouse join key | Drop | Join only. |
| `dw.fact_city_temperature.city_id` | Static warehouse city mapping | Drop as predictor | Pivot key only; raw city temperature fields are the input. |
| `dw.fact_city_temperature.temp_c` | Seven raw `temp_c_<city>` fields, selected by city name | Keep as seven city features | Per-city detail improved the no-lag holdout metrics. |

The executed notebook reports PostgreSQL dtypes and NULL percentages for all 40 columns, as well as Boolean true rates. In the loaded warehouse, `demand_is_imputed` was true for 571/98,968 rows (0.577%), `temp_is_imputed` for 0/98,968 (0%), and `weather_is_preliminary` for 1,947/98,968 (1.967%). Null rates for the three flags were zero.

## Holdout evidence and decisions

The notebook uses a chronological split at the variable cutoff `2024-01-01`: 74,376 training rows before 2024 and 24,424 test rows from 2024 onward. The data had no UTC hourly gaps. All ablations share the same 98,800 complete-case rows after lag alignment. Peak hours are the five local hours with highest training-period mean demand (18–22); hottest days are the top 10% of test dates by daily mean weighted temperature (102 days, threshold 24.51°C).

| Model | Overall MAE (MWh) | Overall MAPE | Overall R² | Peak MAE (MWh) | Peak MAPE | Peak R² | Hottest-day MAE (MWh) | Hottest-day MAPE | Hottest-day R² |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline (hour + weekend mean) | 3,219.328 | 11.771% | 0.219 | 4,610.519 | 16.025% | 0.027 | 8,150.835 | 23.219% | -1.517 |
| Calendar only | 1,890.778 | 6.889% | 0.687 | 2,223.091 | 7.606% | 0.693 | 4,246.993 | 12.161% | 0.091 |
| Calendar + weighted weather | 1,547.142 | 5.773% | 0.814 | 1,294.207 | 4.626% | 0.902 | 2,410.538 | 7.073% | 0.686 |
| Calendar + weighted weather + city temps | 1,503.322 | 5.636% | 0.828 | 1,228.105 | 4.437% | 0.915 | 2,264.262 | 6.722% | 0.721 |
| Calendar + lags | 846.250 | 3.195% | 0.938 | 920.432 | 3.119% | 0.943 | 1,367.596 | 3.953% | 0.894 |
| Calendar + weighted weather + lags | 758.042 | 2.889% | 0.953 | 692.958 | 2.417% | 0.970 | 1,098.761 | 3.243% | 0.934 |
| Calendar + weighted weather + city temps + lags | 747.883 | 2.851% | 0.954 | 653.802 | 2.291% | 0.974 | 1,081.180 | 3.187% | 0.936 |

**Calendar and weather:** weighted weather materially improves on calendar alone; adding the seven city temperatures gives a further 43.8 MWh overall MAE reduction and also improves peak and hottest-day MAE. Retain the weather and city fields. The notebook plots show the temperature-bin shape, city correlations, month/hour and weekday patterns, weekend/holiday differences, solar and cloud relationships, and redundancy of temperature-derived fields.

**Does weather still help with lags?** Yes. On the same holdout, adding weighted weather to `Calendar + lags` reduces MAE by 88.2 MWh overall, 227.5 MWh at peak hours, and 268.8 MWh on hottest days. This comparison excludes city temperatures, isolating the weighted-weather contribution.

The best no-lag model by overall 2024+ MAE is `Calendar + weighted weather + city temps`. Its yearly test metrics and those of the full lag model are:

| Model | Test year | Test rows | Test period (local) | MAE (MWh) | MAPE | R² |
|---|---|---:|---|---:|---:|---:|
| Calendar + weighted weather + city temps | 2024 | 8,784 | 2024-01-01 to 2024-12-31 23:00 | 1,339.463 | 5.208% | 0.877 |
| Calendar + weighted weather + city temps + lags | 2024 | 8,784 | 2024-01-01 to 2024-12-31 23:00 | 711.264 | 2.798% | 0.961 |
| Calendar + weighted weather + city temps | 2025 | 8,760 | 2025-01-01 to 2025-12-31 23:00 | 1,435.394 | 5.527% | 0.803 |
| Calendar + weighted weather + city temps + lags | 2025 | 8,760 | 2025-01-01 to 2025-12-31 23:00 | 692.907 | 2.709% | 0.947 |
| Calendar + weighted weather + city temps | 2026 (partial) | 6,880 | 2026-01-01 to 2026-10-14 16:00 | 1,799.017 | 6.322% | 0.781 |
| Calendar + weighted weather + city temps + lags | 2026 (partial) | 6,880 | 2026-01-01 to 2026-10-14 16:00 | 864.634 | 3.098% | 0.948 |

These are per-year subsets of the same 2024+ holdout. The rising no-lag MAE indicates worsening error across these years; the lag model remains more accurate but also has a higher MAE on the 2026 partial period than in 2024–2025. Year is used only to group this report, never as a feature.

**Are lags worth it?** Yes for this rolling one-step evaluation: adding `lag_24`, `lag_48`, and `lag_168` reduced overall MAE by 755.4 MWh (50.25%), peak MAE by 574.3 MWh (46.76%), and hottest-day MAE by 1,183.1 MWh (52.25%) relative to the no-lag city-weather model. These lags use only prior observed targets and the split remains time-based. However, the current UI contract supplies only one raw row and no demand history. Therefore lags are **not in this serving feature spec**. Reconsider them only if a future app contract adds a reliable source of the preceding 24/48/168 hourly targets.

**Imputed demand rows:** training without the 419 flagged pre-2024 rows changed all-test MAE from 1,503.322 to 1,502.832 MWh and observed-only test MAE from 1,502.859 to 1,502.561 MWh; R² rounded to 0.828 / 0.829 in both cases. The gain is only 0.5 MWh and 0.3 MWh, respectively. Do **not** exclude imputed rows from training on this evidence; retain the flag for quality reporting and revisit if imputation quality changes.

## Training and promotion defaults

Training splits on local `datetime_local`: rows before the cutoff train the model, and rows on/after it form the holdout. The default cutoff is `2024-01-01`; `TRAIN_CUTOFF` or `--cutoff` can override it. The model pipeline uses median imputation followed by `HistGradientBoostingRegressor` with the notebook settings (`max_iter=120`, `learning_rate=0.08`, `max_leaf_nodes=31`, `l2_regularization=1.0`, `early_stopping=False`, `random_state=42`).

Promotion uses overall held-out MAE: require at least 1% improvement over the hour+weekend baseline, and do not allow more than 1% regression against the currently active model evaluated on the same holdout. Configure these thresholds with `PROMOTION_MIN_BASELINE_IMPROVEMENT` / `--min-baseline-improvement` and `PROMOTION_CURRENT_MODEL_TOLERANCE` / `--current-model-tolerance`. Keep the newest five model versions by default (`MODEL_KEEP_VERSIONS` / `--keep-versions`); the active model is retained even if older.

## Roadmap

- **v1 — no-lag what-if model:** use the selected raw-row feature vector to estimate demand for a supplied scenario row. Serving remains database-free.
- **v2 — lag-based forecast mode:** add `lag_24`, `lag_48`, and `lag_168`; this mode requires reliable demand history from the warehouse and is a separate serving contract from v1.

## Reproducibility

Install the host-only packages from [`requirements-dev.txt`](../requirements-dev.txt), ensure the local PostgreSQL service is running, then execute all cells in [`01_feature_selection.ipynb`](../notebooks/01_feature_selection.ipynb). The checked-in notebook is fully executed with outputs and plots saved. `requirements-dev.txt` is not used by the pipeline Docker image.
