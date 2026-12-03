import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import psycopg2
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.metrics import mean_absolute_error, r2_score

OUT = Path("forecast_output")
OUT.mkdir(exist_ok=True)
TEST_START_YEAR = 2024

QUERY = """
SELECT d.datetime_local,
       d.year, d.month, d.hour, d.day_of_week, d.is_weekend,
       (h.is_holiday_observed OR h.is_holiday_ca_observed) AS is_holiday,
       f.demand_mwh,
       w.temp_pop_wt_c, w.cdh_65, w.hdh_65,
       w.shortwave_radiation_pop_wt_wm2 AS solar_wm2,
       w.cloud_cover_pop_wt_pct AS cloud_pct
FROM dw.fact_demand f
JOIN dw.dim_datetime d ON d.datetime_id = f.datetime_id
JOIN dw.dim_holiday  h ON h.holiday_id  = d.holiday_id
JOIN dw.fact_weather_weighted w ON w.datetime_id = f.datetime_id
ORDER BY d.datetime_utc
"""

FEATURES = [
    "temp_pop_wt_c", "cdh_65", "hdh_65", "solar_wm2", "cloud_pct",
    "hour", "month", "day_of_week", "is_weekend", "is_holiday",
]


def load_data():
    conn = psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )
    try:
        df = pd.read_sql(QUERY, conn)
    finally:
        conn.close()
    df["demand_mwh"] = df["demand_mwh"].astype(float)
    for c in ["temp_pop_wt_c", "cdh_65", "hdh_65", "solar_wm2", "cloud_pct"]:
        df[c] = df[c].astype(float)
    df["is_weekend"] = df["is_weekend"].astype(int)
    df["is_holiday"] = df["is_holiday"].astype(int)
    return df.dropna(subset=FEATURES).reset_index(drop=True)


def report(name, y_true, y_pred):
    mae = mean_absolute_error(y_true, y_pred)
    mape = float(np.mean(np.abs((y_true - y_pred) / y_true)) * 100)
    r2 = r2_score(y_true, y_pred)
    print(f"{name:<28} MAE={mae:8.0f} MWh   MAPE={mape:5.2f}%   R2={r2:.3f}")
    return {"model": name, "mae_mwh": round(mae), "mape_pct": round(mape, 2),
            "r2": round(r2, 3)}


def main():
    df = load_data()
    train = df[df["year"] < TEST_START_YEAR]
    test = df[df["year"] >= TEST_START_YEAR].copy()
    print(f"rows: {len(df):,}  train: {len(train):,}  test: {len(test):,}")

    base = (train.groupby(["hour", "is_weekend"])["demand_mwh"].mean()
            .rename("baseline").reset_index())
    test = test.merge(base, on=["hour", "is_weekend"], how="left")

    model = HistGradientBoostingRegressor(
        max_iter=400, learning_rate=0.06, random_state=42)
    model.fit(train[FEATURES], train["demand_mwh"])
    test["predicted_mwh"] = model.predict(test[FEATURES])

    results = [
        report("Baseline (hour + weekend)", test["demand_mwh"], test["baseline"]),
        report("Gradient boosting", test["demand_mwh"], test["predicted_mwh"]),
    ]
    pd.DataFrame(results).to_csv(OUT / "metrics.csv", index=False)

    test["error_mwh"] = test["predicted_mwh"] - test["demand_mwh"]
    test[["datetime_local", "demand_mwh", "predicted_mwh", "baseline",
          "error_mwh", "temp_pop_wt_c", "hour", "month"]].to_csv(
        OUT / "predictions.csv", index=False)

    imp = permutation_importance(
        model, test[FEATURES], test["demand_mwh"],
        n_repeats=5, random_state=42, n_jobs=-1)
    imp_df = (pd.DataFrame({"feature": FEATURES, "importance": imp.importances_mean})
              .sort_values("importance", ascending=False))
    imp_df.to_csv(OUT / "feature_importance.csv", index=False)
    print("\nFeature importance:\n", imp_df.to_string(index=False))

    day = test.assign(date=pd.to_datetime(test["datetime_local"]).dt.date)
    hot_day = day.groupby("date")["temp_pop_wt_c"].max().idxmax()
    start = pd.Timestamp(hot_day) - pd.Timedelta(days=3)
    wk = test[(pd.to_datetime(test["datetime_local"]) >= start) &
              (pd.to_datetime(test["datetime_local"]) < start + pd.Timedelta(days=7))]
    fig, ax = plt.subplots(figsize=(10, 4))
    t = pd.to_datetime(wk["datetime_local"])
    ax.plot(t, wk["demand_mwh"], label="Actual", color="#0b1e5b", lw=2)
    ax.plot(t, wk["predicted_mwh"], label="Predicted", color="#d89b00", lw=2)
    ax.set_title(f"Actual vs predicted demand: heat-wave week around {hot_day}")
    ax.set_ylabel("MWh")
    ax.legend()
    fig.tight_layout()
    fig.savefig(OUT / "actual_vs_predicted_hot_week.png", dpi=150)

    fig, ax = plt.subplots(figsize=(7, 4))
    ax.barh(imp_df["feature"][::-1], imp_df["importance"][::-1], color="#0b1e5b")
    ax.set_title("What drives the forecast?")
    fig.tight_layout()
    fig.savefig(OUT / "feature_importance.png", dpi=150)
    print(f"\nSaved results to {OUT.resolve()}")


if __name__ == "__main__":
    main()
