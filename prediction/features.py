"""Feature engineering for the database-backed trainer and raw-row app."""

import numpy as np
import pandas as pd

from scripts.cleaning_utils import (
    parse_local_wall_time,
    parse_numeric,
    parse_strict_boolean,
)

FEATURES = [
    "hour",
    "day_of_week",
    "month",
    "is_holiday",
    "is_dst_transition_day",
    "temp_pop_wt_c",
    "shortwave_radiation_pop_wt_wm2",
    "cloud_cover_pop_wt_pct",
    "temp_c_los_angeles",
    "temp_c_riverside",
    "temp_c_san_diego",
    "temp_c_san_francisco",
    "temp_c_san_jose",
    "temp_c_sacramento",
    "temp_c_fresno",
]

REQUIRED_RAW_COLUMNS = [
    "datetime_local",
    "is_holiday_statutory",
    "is_holiday_observed",
    "is_holiday_ca_statutory",
    "is_holiday_ca_observed",
    "is_dst_transition_day",
    "temp_pop_wt_c",
    "shortwave_radiation_pop_wt_wm2",
    "cloud_cover_pop_wt_pct",
    "temp_c_los_angeles",
    "temp_c_riverside",
    "temp_c_san_diego",
    "temp_c_san_francisco",
    "temp_c_san_jose",
    "temp_c_sacramento",
    "temp_c_fresno",
]

_HOLIDAY_COLUMNS = [
    "is_holiday_statutory",
    "is_holiday_observed",
    "is_holiday_ca_statutory",
    "is_holiday_ca_observed",
]
_BOOLEAN_COLUMNS = [*_HOLIDAY_COLUMNS, "is_dst_transition_day"]
_TEMPERATURE_COLUMNS = [
    "temp_pop_wt_c",
    "temp_c_los_angeles",
    "temp_c_riverside",
    "temp_c_san_diego",
    "temp_c_san_francisco",
    "temp_c_san_jose",
    "temp_c_sacramento",
    "temp_c_fresno",
]
_WEATHER_NUMERIC_COLUMNS = [
    *_TEMPERATURE_COLUMNS,
    "shortwave_radiation_pop_wt_wm2",
    "cloud_cover_pop_wt_pct",
]
_OPTIONAL_CALENDAR_COLUMNS = {
    "hour": ("hour", 0, 23),
    "day_of_week": ("dayofweek", 0, 6),
    "month": ("month", 1, 12),
}

_TRAINING_QUERY = """
SELECT
    dt.datetime_local,
    dt.hour,
    dt.day_of_week,
    dt.month,
    holiday.is_holiday_statutory,
    holiday.is_holiday_observed,
    holiday.is_holiday_ca_statutory,
    holiday.is_holiday_ca_observed,
    dt.is_dst_transition_day,
    weather.temp_pop_wt_c,
    weather.shortwave_radiation_pop_wt_wm2,
    weather.cloud_cover_pop_wt_pct,
    city_temps.temp_c_los_angeles,
    city_temps.temp_c_riverside,
    city_temps.temp_c_san_diego,
    city_temps.temp_c_san_francisco,
    city_temps.temp_c_san_jose,
    city_temps.temp_c_sacramento,
    city_temps.temp_c_fresno,
    demand.demand_mwh,
    demand.demand_is_imputed
FROM dw.fact_demand AS demand
JOIN dw.dim_datetime AS dt
  ON dt.datetime_id = demand.datetime_id
JOIN dw.dim_holiday AS holiday
  ON holiday.holiday_id = dt.holiday_id
JOIN dw.fact_weather_weighted AS weather
  ON weather.datetime_id = demand.datetime_id
JOIN (
    SELECT
        temperature.datetime_id,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'Los Angeles'
        ) AS temp_c_los_angeles,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'Riverside'
        ) AS temp_c_riverside,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'San Diego'
        ) AS temp_c_san_diego,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'San Francisco'
        ) AS temp_c_san_francisco,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'San Jose'
        ) AS temp_c_san_jose,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'Sacramento'
        ) AS temp_c_sacramento,
        MAX(temperature.temp_c) FILTER (
            WHERE city.city_name = 'Fresno'
        ) AS temp_c_fresno
    FROM dw.fact_city_temperature AS temperature
    JOIN dw.dim_city AS city
      ON city.city_id = temperature.city_id
    GROUP BY temperature.datetime_id
) AS city_temps
  ON city_temps.datetime_id = demand.datetime_id
ORDER BY dt.datetime_utc;
"""


def _format_row_values(series: pd.Series, mask: pd.Series) -> str:
    entries = [
        f"{index}={value!r}"
        for index, value in series.loc[mask].head(5).items()
    ]
    remaining = int(mask.sum()) - len(entries)
    if remaining:
        entries.append(f"and {remaining} more")
    return ", ".join(entries)


def _parse_local_times(
    values: pd.Series,
    *,
    source_has_offset: bool,
    errors: list[str],
) -> pd.Series | None:
    try:
        local_times = parse_local_wall_time(
            values,
            source_has_offset=source_has_offset,
        )
    except (TypeError, ValueError, OverflowError):
        parsed_values = []
        invalid_values = []
        for index, value in values.items():
            if pd.isna(value):
                parsed_values.append(pd.NaT)
                invalid_values.append((index, value, "missing"))
                continue
            try:
                parsed = parse_local_wall_time(
                    pd.Series([value]),
                    source_has_offset=source_has_offset,
                )
                parsed_values.append(parsed.iloc[0])
            except (TypeError, ValueError, OverflowError):
                parsed_values.append(pd.NaT)
                invalid_values.append((index, value, "unparsable"))
        for index, value, reason in invalid_values:
            errors.append(
                f"row {index}: datetime_local is {reason} ({value!r})"
            )
        if invalid_values:
            return None
        local_times = pd.Series(
            pd.to_datetime(parsed_values),
            index=values.index,
        )
        return local_times

    missing = local_times.isna()
    for index, value in values.loc[missing].items():
        reason = "missing" if pd.isna(value) else "unparsable"
        errors.append(f"row {index}: datetime_local is {reason} ({value!r})")
    return local_times


def _validate_optional_calendar(
    df_raw: pd.DataFrame,
    local_times: pd.Series,
    errors: list[str],
) -> None:
    for column, (datetime_attribute, minimum, maximum) in (
        _OPTIONAL_CALENDAR_COLUMNS.items()
    ):
        if column not in df_raw.columns:
            continue

        raw_values = df_raw[column]
        numeric_values = parse_numeric(raw_values, errors="coerce")
        expected = getattr(local_times.dt, datetime_attribute)
        boolean_values = raw_values.map(
            lambda value: isinstance(value, (bool, np.bool_))
        )
        finite = pd.Series(
            np.isfinite(
                numeric_values.to_numpy(dtype="float64", na_value=np.nan)
            ),
            index=numeric_values.index,
        )
        invalid = (
            raw_values.isna()
            | numeric_values.isna()
            | ~finite
            | numeric_values.mod(1).ne(0)
            | numeric_values.lt(minimum)
            | numeric_values.gt(maximum)
            | numeric_values.ne(expected)
            | boolean_values
        )
        if invalid.any():
            errors.append(
                f"{column} must be an integer matching datetime_local "
                f"({minimum}..{maximum}); invalid rows: "
                f"{_format_row_values(raw_values, invalid)}"
            )


def _prepare_inputs(
    df_raw: pd.DataFrame,
    *,
    source_has_offset: bool,
) -> tuple[
    pd.Series | None,
    dict[str, pd.Series],
    dict[str, pd.Series],
    list[str],
]:
    if not isinstance(df_raw, pd.DataFrame):
        return None, {}, {}, [
            f"Expected a pandas DataFrame, got {type(df_raw).__name__}."
        ]
    if df_raw.columns.duplicated().any():
        duplicates = df_raw.columns[df_raw.columns.duplicated()].tolist()
        return None, {}, {}, [f"Duplicate input columns: {duplicates}."]

    missing_columns = [
        column for column in REQUIRED_RAW_COLUMNS if column not in df_raw.columns
    ]
    errors = (
        [f"Missing required raw columns: {missing_columns}."]
        if missing_columns
        else []
    )
    local_times = None
    if "datetime_local" in df_raw.columns:
        local_times = _parse_local_times(
            df_raw["datetime_local"],
            source_has_offset=source_has_offset,
            errors=errors,
        )

    boolean_values: dict[str, pd.Series] = {}
    for column in _BOOLEAN_COLUMNS:
        if column not in df_raw.columns:
            continue
        try:
            parsed = parse_strict_boolean(df_raw[column], column)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        missing = parsed.isna()
        if missing.any():
            errors.append(
                f"{column} cannot be missing; rows: "
                f"{_format_row_values(df_raw[column], missing)}"
            )
        boolean_values[column] = parsed

    numeric_values: dict[str, pd.Series] = {}
    for column in _WEATHER_NUMERIC_COLUMNS:
        if column not in df_raw.columns:
            continue
        raw_values = df_raw[column]
        parsed = parse_numeric(raw_values, errors="coerce")
        numeric_values[column] = parsed

        missing = raw_values.isna()
        if missing.any():
            errors.append(
                f"{column} cannot be missing; rows: "
                f"{_format_row_values(raw_values, missing)}"
            )

        non_numeric = raw_values.notna() & parsed.isna()
        if non_numeric.any():
            errors.append(
                f"{column} must be numeric; rows: "
                f"{_format_row_values(raw_values, non_numeric)}"
            )

        boolean_as_number = raw_values.map(
            lambda value: isinstance(value, (bool, np.bool_))
        )
        if boolean_as_number.any():
            errors.append(
                f"{column} must be numeric, not boolean; rows: "
                f"{_format_row_values(raw_values, boolean_as_number)}"
            )

        finite = pd.Series(
            np.isfinite(parsed.to_numpy(dtype="float64", na_value=np.nan)),
            index=parsed.index,
        )
        non_finite = parsed.notna() & ~finite
        if non_finite.any():
            errors.append(
                f"{column} must be finite; rows: "
                f"{_format_row_values(raw_values, non_finite)}"
            )

        if column in _TEMPERATURE_COLUMNS:
            outside = parsed.lt(-10) | parsed.gt(50)
            expected_range = "-10..50 degrees C"
        elif column == "shortwave_radiation_pop_wt_wm2":
            outside = parsed.lt(0)
            expected_range = "at least 0 W/m2"
        else:
            outside = parsed.lt(0) | parsed.gt(100)
            expected_range = "0..100 percent"
        if outside.any():
            errors.append(
                f"{column} must be {expected_range}; out-of-range rows: "
                f"{_format_row_values(raw_values, outside)}"
            )

    if local_times is not None:
        _validate_optional_calendar(df_raw, local_times, errors)

    return local_times, boolean_values, numeric_values, errors


def _feature_frame(
    local_times: pd.Series,
    boolean_values: dict[str, pd.Series],
    numeric_values: dict[str, pd.Series],
) -> pd.DataFrame:
    is_holiday = boolean_values[_HOLIDAY_COLUMNS[0]].astype(bool)
    for column in _HOLIDAY_COLUMNS[1:]:
        is_holiday |= boolean_values[column].astype(bool)

    values = {
        "hour": local_times.dt.hour.astype("int8"),
        "day_of_week": local_times.dt.dayofweek.astype("int8"),
        "month": local_times.dt.month.astype("int8"),
        "is_holiday": is_holiday.astype("int8"),
        "is_dst_transition_day": boolean_values[
            "is_dst_transition_day"
        ].astype("int8"),
    }
    values.update(
        {
            column: numeric_values[column].astype("float64")
            for column in _WEATHER_NUMERIC_COLUMNS
        }
    )
    return pd.DataFrame(values, index=local_times.index).loc[:, FEATURES]


def validate_raw(df_raw: pd.DataFrame) -> list[str]:
    """Return readable validation errors for a raw Kaggle-format dataframe."""

    _, _, _, errors = _prepare_inputs(df_raw, source_has_offset=True)
    return errors


def transform_raw(df_raw: pd.DataFrame) -> pd.DataFrame:
    """Transform raw Kaggle-format rows into the ordered v1 feature vector."""

    local_times, boolean_values, numeric_values, errors = _prepare_inputs(
        df_raw,
        source_has_offset=True,
    )
    if errors:
        raise ValueError("Invalid raw input:\n- " + "\n- ".join(errors))
    if local_times is None:
        raise ValueError("Invalid raw input: datetime_local could not be parsed.")
    return _feature_frame(local_times, boolean_values, numeric_values)


def build_training_frame(conn) -> pd.DataFrame:
    """Read the warehouse feature columns and target using one SQL query."""

    with conn.cursor() as cursor:
        cursor.execute(_TRAINING_QUERY)
        columns = [description[0] for description in cursor.description]
        rows = cursor.fetchall()
    warehouse = pd.DataFrame(rows, columns=columns)

    local_times, boolean_values, numeric_values, errors = _prepare_inputs(
        warehouse,
        source_has_offset=False,
    )
    if errors:
        raise ValueError(
            "Invalid warehouse feature inputs:\n- " + "\n- ".join(errors)
        )
    if local_times is None:
        raise ValueError("Warehouse datetime_local could not be parsed.")

    target = parse_numeric(warehouse["demand_mwh"]).astype("float64")
    invalid_target = target.isna() | ~np.isfinite(target) | target.le(0)
    if invalid_target.any():
        raise ValueError(
            "Warehouse demand_mwh contains missing, non-finite, or "
            "non-positive values."
        )

    result = _feature_frame(local_times, boolean_values, numeric_values)
    result["demand_mwh"] = target
    result["datetime_local"] = local_times
    result["demand_is_imputed"] = pd.Series(
        warehouse["demand_is_imputed"].array,
        index=warehouse.index,
        dtype="boolean",
    )
    return result[
        [*FEATURES, "demand_mwh", "datetime_local", "demand_is_imputed"]
    ]
