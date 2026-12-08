"""Database-free Streamlit UI for the active hourly demand model."""

import json
import os
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import streamlit as st
from sklearn.metrics import mean_absolute_error, r2_score

try:
    from features import FEATURES, transform_raw, validate_raw
except ModuleNotFoundError as exc:
    if exc.name != "features":
        raise
    from prediction.features import FEATURES, transform_raw, validate_raw

MODEL_DIR = Path(os.getenv("MODEL_DIR", "/models"))

SINGLE_ROW_DEFAULTS = {
    "datetime_local": "2026-10-14T16:00:00-07:00",
    "is_holiday_statutory": False,
    "is_holiday_observed": False,
    "is_holiday_ca_statutory": False,
    "is_holiday_ca_observed": False,
    "is_dst_transition_day": False,
    "temp_pop_wt_c": 27.351061405250448,
    "shortwave_radiation_pop_wt_wm2": 517.381558486335,
    "cloud_cover_pop_wt_pct": 0.0,
    "temp_c_los_angeles": 28.7,
    "temp_c_riverside": 27.6,
    "temp_c_san_diego": 26.3,
    "temp_c_san_francisco": 25.3,
    "temp_c_san_jose": 25.5,
    "temp_c_sacramento": 27.0,
    "temp_c_fresno": 26.5,
}

BOOLEAN_COLUMNS = (
    "is_holiday_statutory",
    "is_holiday_observed",
    "is_holiday_ca_statutory",
    "is_holiday_ca_observed",
    "is_dst_transition_day",
)
TEMPERATURE_COLUMNS = (
    "temp_pop_wt_c",
    "temp_c_los_angeles",
    "temp_c_riverside",
    "temp_c_san_diego",
    "temp_c_san_francisco",
    "temp_c_san_jose",
    "temp_c_sacramento",
    "temp_c_fresno",
)


@st.cache_resource(max_entries=1)
def _load_model_cached(model_dir: str, pointer_contents: bytes):
    pointer = json.loads(pointer_contents)
    model_name = pointer.get("model_file")
    metadata_name = pointer.get("metadata_file")
    if (
        not isinstance(model_name, str)
        or Path(model_name).name != model_name
        or not model_name.startswith("model_")
        or not model_name.endswith(".joblib")
        or not isinstance(metadata_name, str)
        or Path(metadata_name).name != metadata_name
        or not metadata_name.startswith("model_")
        or not metadata_name.endswith(".json")
    ):
        raise ValueError("current.json contains invalid artifact filenames.")

    directory = Path(model_dir)
    model_path = directory / model_name
    metadata_path = directory / metadata_name
    if not model_path.is_file() or not metadata_path.is_file():
        raise FileNotFoundError(
            "current.json points to a missing model or metadata file."
        )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata.get("feature_list") != list(FEATURES):
        raise ValueError(
            "The active model feature list does not match this app version."
        )
    model = joblib.load(model_path)
    if not callable(getattr(model, "predict", None)):
        raise ValueError("The active model artifact has no predict() method.")
    return model, metadata, model_name


def _load_active_model():
    pointer_path = MODEL_DIR / "current.json"
    if not pointer_path.is_file():
        return None
    pointer_contents = pointer_path.read_bytes()
    return _load_model_cached(str(MODEL_DIR.resolve()), pointer_contents)


def _show_model_metadata(metadata: dict, model_name: str) -> None:
    train = metadata.get("train", {})
    overall = (
        metadata.get("metrics", {})
        .get("candidate", {})
        .get("overall", {})
    )
    st.sidebar.subheader("Active model")
    st.sidebar.caption(
        f"Version: {metadata.get('created_at_utc', model_name)}"
    )
    st.sidebar.write(
        "Training range: "
        f"{train.get('start_local', 'unknown')} to "
        f"{train.get('end_local', 'unknown')}"
    )
    st.sidebar.write(
        f"Training rows: {train.get('rows', 'unknown')}"
    )
    st.sidebar.markdown("**Held-out candidate metrics**")
    st.sidebar.write(
        f"MAE: {overall.get('mae_mwh', 'n/a')} MWh  \n"
        f"MAPE: {overall.get('mape_pct', 'n/a')}%  \n"
        f"R²: {overall.get('r2', 'n/a')}"
    )
    with st.sidebar.expander("All stored metrics"):
        st.json(metadata.get("metrics", {}))


def _predict_rows(raw_rows: pd.DataFrame, model) -> pd.DataFrame | None:
    errors = validate_raw(raw_rows)
    if errors:
        st.error("Please fix the raw input:\n\n- " + "\n- ".join(errors))
        return None

    try:
        features = transform_raw(raw_rows)
        predictions = np.asarray(model.predict(features), dtype="float64")
    except (TypeError, ValueError, KeyError) as exc:
        st.error(f"Prediction failed: {exc}")
        return None

    if len(predictions) != len(raw_rows) or not np.isfinite(predictions).all():
        st.error("The model returned missing or non-finite predictions.")
        return None

    results = raw_rows.copy()
    results["predicted_demand_mwh"] = predictions
    return results


def _show_actual_metrics(results: pd.DataFrame) -> None:
    if "demand_mwh" not in results.columns:
        return

    actual = pd.to_numeric(
        results["demand_mwh"],
        errors="coerce",
    ).to_numpy(dtype="float64", na_value=np.nan)
    predicted = results["predicted_demand_mwh"].to_numpy(dtype="float64")
    valid = np.isfinite(actual) & (actual > 0)
    if not valid.any():
        st.info("No positive numeric demand_mwh values were available for evaluation.")
        return

    actual = actual[valid]
    predicted = predicted[valid]
    mae = mean_absolute_error(actual, predicted)
    mape = np.mean(np.abs((actual - predicted) / actual)) * 100
    r2 = (
        r2_score(actual, predicted)
        if len(actual) >= 2 and np.var(actual) > 0
        else None
    )
    st.subheader("Actual-demand evaluation")
    st.caption(f"Metrics use {len(actual)} rows with positive numeric demand_mwh.")
    col_mae, col_mape, col_r2 = st.columns(3)
    col_mae.metric("MAE", f"{mae:,.2f} MWh")
    col_mape.metric("MAPE", f"{mape:.2f}%")
    col_r2.metric("R²", f"{r2:.4f}" if r2 is not None else "N/A")


def _show_batch_results(results: pd.DataFrame) -> None:
    st.subheader("Predictions")
    st.dataframe(results, use_container_width=True, hide_index=True)
    st.download_button(
        "Download results CSV",
        data=results.to_csv(index=False).encode("utf-8"),
        file_name="demand_predictions.csv",
        mime="text/csv",
        key="download_results",
    )

    chart_times = pd.to_datetime(
        results["datetime_local"],
        errors="coerce",
        utc=True,
    ).dt.tz_convert("America/Los_Angeles").dt.strftime("%Y-%m-%d %H:%M")
    chart_data = pd.DataFrame(
        {
            "datetime_local": chart_times,
            "Predicted demand (MWh)": results[
                "predicted_demand_mwh"
            ].to_numpy(),
        }
    )
    if "demand_mwh" in results.columns:
        actual = pd.to_numeric(results["demand_mwh"], errors="coerce")
        chart_data["Actual demand (MWh)"] = actual.to_numpy(
            dtype="float64",
            na_value=np.nan,
        )
    chart_data = chart_data.sort_values("datetime_local")
    st.subheader("Demand over time")
    if chart_data["datetime_local"].nunique() >= 2:
        st.line_chart(
            chart_data,
            x="datetime_local",
            y=[
                column
                for column in chart_data.columns
                if column != "datetime_local"
            ],
        )
    else:
        st.info(
            "At least two distinct timestamps are needed to draw the demand "
            "line chart."
        )
    _show_actual_metrics(results)


def _single_row_form() -> pd.DataFrame | None:
    with st.form("single_row_form"):
        st.caption(
            "Initial values come from a real raw-data row; numeric limits "
            "match feature validation."
        )
        datetime_local = st.text_input(
            "datetime_local",
            value=SINGLE_ROW_DEFAULTS["datetime_local"],
            help="Use the Kaggle timestamp format with its UTC offset.",
        )

        st.markdown("**Holiday and calendar flags**")
        boolean_columns = st.columns(2)
        values = {"datetime_local": datetime_local}
        for index, column in enumerate(BOOLEAN_COLUMNS):
            with boolean_columns[index % len(boolean_columns)]:
                values[column] = st.checkbox(
                    column,
                    value=SINGLE_ROW_DEFAULTS[column],
                    key=f"input_{column}",
                )

        st.markdown("**Weather fields**")
        weather_columns = st.columns(2)
        for index, column in enumerate(TEMPERATURE_COLUMNS):
            with weather_columns[index % len(weather_columns)]:
                values[column] = st.number_input(
                    column,
                    min_value=-10.0,
                    max_value=50.0,
                    value=float(SINGLE_ROW_DEFAULTS[column]),
                    step=0.1,
                    key=f"input_{column}",
                )
        with weather_columns[0]:
            values["shortwave_radiation_pop_wt_wm2"] = st.number_input(
                "shortwave_radiation_pop_wt_wm2",
                min_value=0.0,
                value=float(
                    SINGLE_ROW_DEFAULTS["shortwave_radiation_pop_wt_wm2"]
                ),
                step=1.0,
                key="input_shortwave_radiation_pop_wt_wm2",
            )
        with weather_columns[1]:
            values["cloud_cover_pop_wt_pct"] = st.number_input(
                "cloud_cover_pop_wt_pct",
                min_value=0.0,
                max_value=100.0,
                value=float(SINGLE_ROW_DEFAULTS["cloud_cover_pop_wt_pct"]),
                step=0.1,
                key="input_cloud_cover_pop_wt_pct",
            )

        submitted = st.form_submit_button("Predict demand")

    return pd.DataFrame([values]) if submitted else None


def main() -> None:
    st.set_page_config(page_title="CAISO Demand Prediction", layout="wide")
    st.title("CAISO Hourly Demand Prediction")
    st.caption(
        "Estimate demand from one raw Kaggle-format row or a batch CSV. "
        "This app does not connect to PostgreSQL."
    )

    try:
        active = _load_active_model()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        st.error(f"Could not load the active model from {MODEL_DIR}: {exc}")
        st.stop()
    if active is None:
        st.warning(
            f"No active model is available in {MODEL_DIR}. "
            "Train and promote a model before requesting predictions."
        )
        st.stop()

    model, metadata, model_name = active
    _show_model_metadata(metadata, model_name)

    mode = st.radio(
        "Input mode",
        ("Single row", "Batch CSV upload"),
        horizontal=True,
        key="input_mode",
    )
    if mode == "Single row":
        raw_rows = _single_row_form()
        if raw_rows is not None:
            results = _predict_rows(raw_rows, model)
            if results is not None:
                st.subheader("Prediction")
                st.metric(
                    "Predicted demand_mwh",
                    f"{results.loc[0, 'predicted_demand_mwh']:,.2f} MWh",
                )
                st.dataframe(
                    results[["datetime_local", "predicted_demand_mwh"]],
                    use_container_width=True,
                    hide_index=True,
                )
    else:
        upload = st.file_uploader(
            "Upload a raw Kaggle-format CSV",
            type=["csv"],
            key="raw_csv_upload",
        )
        if upload is not None and st.button(
            "Predict batch",
            key="predict_batch",
        ):
            try:
                raw_rows = pd.read_csv(upload)
            except (UnicodeDecodeError, pd.errors.ParserError, ValueError) as exc:
                st.error(f"Could not read the uploaded CSV: {exc}")
                return
            results = _predict_rows(raw_rows, model)
            if results is not None:
                _show_batch_results(results)


main()
