"""Shared type conversions used by the pipeline and prediction features."""

import pandas as pd


def parse_datetime_utc(values: pd.Series) -> pd.Series:
    return pd.to_datetime(values, errors="raise", utc=True)


def parse_local_wall_time(
    values: pd.Series,
    *,
    source_has_offset: bool = True,
) -> pd.Series:
    if not source_has_offset:
        return pd.to_datetime(values, errors="raise")

    return (
        pd.to_datetime(values, errors="raise", utc=True)
        .dt.tz_convert("America/Los_Angeles")
        .dt.tz_localize(None)
    )


def parse_numeric(
    values: pd.Series,
    *,
    errors: str = "raise",
) -> pd.Series:
    return pd.to_numeric(values, errors=errors)


def parse_integer(values: pd.Series) -> pd.Series:
    return parse_numeric(values).astype("Int64")


def parse_strict_boolean(
    values: pd.Series,
    column_name: str | None = None,
) -> pd.Series:
    label = column_name or values.name or "column"
    normalized = values.astype("string")
    invalid = values.notna() & ~normalized.isin(["True", "False"])

    if invalid.any():
        examples = values.loc[invalid].unique().tolist()
        raise ValueError(f"Invalid boolean values in {label}: {examples}")

    return normalized.map({"True": True, "False": False}).astype("boolean")
