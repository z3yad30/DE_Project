# Power BI Dashboard

The Power BI Desktop dashboard has three pages, one for each analytical question. Its visuals use the six views in the PostgreSQL `dw` schema.

## Files

| Asset | Location |
|---|---|
| Dashboard | [DE_Project_Dashboard.pbix](dashboard/DE_Project_Dashboard.pbix) |
| Presentation | [DE_Project_Presentation.pptx](dashboard/DE_Project_Presentation.pptx) |
| Page screenshots | [screenshots/](dashboard/screenshots/) |

## Pages and source views

| Page | Question | Views | Visuals |
|---|---|---|---|
| Q1 Temperature vs Demand | At what temperatures does demand rise? | `dw.v_q1_demand_by_temp_bin`, `dw.v_q1_demand_slope` | Average demand by temperature bin, step-up between bins, KPI cards. |
| Q2 Daily Load Shape | How does the hourly load shape vary by year and season? | `dw.v_q2_load_shape_by_year_season_hour`, `dw.v_q2_midday_dip` | Hourly load shape, midday dip by season, `year` and `season` slicers, KPI cards. |
| Q3 Cities and Peak Hours | How do city temperatures and calendar patterns relate to demand? | `dw.v_q3_city_temp_demand_corr`, `dw.v_q3_peak_by_hour_weekend_holiday` | City temperature-demand correlation, weekday/weekend hourly matrix, KPI cards. |

## Connect and refresh

Start the services and complete a successful flow run as described in the [README](../README.md#run-everything). Power BI Desktop is separate from Docker Compose.

In Power BI Desktop, connect to **PostgreSQL database** using server `localhost:5432`, database `POSTGRES_DB`, and the `POSTGRES_USER` / `POSTGRES_PASSWORD` values from `.env`. Select the six views above in schema `dw`, then open `dashboard/DE_Project_Dashboard.pbix`. If its source settings differ, use **Transform data → Data source settings → Change Source** and set the same server and database. Enter the PostgreSQL credentials under **Edit Permissions → Database**, choose **Close & Apply**, and refresh. If Power BI prompts for the PostgreSQL/Npgsql provider, install it and restart Power BI Desktop.

The `.pbix` does not store a password. Do not commit credentials.

## Reconcile dashboard values

The query below computes the displayed KPIs from the warehouse views:

```bash
set -a; . ./.env; set +a
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -P pager=off <<'SQL'
WITH q1 AS (
    SELECT
        MAX(avg_demand_mwh) AS peak_avg_demand,
        MAX(demand_increase_from_previous_bin_mwh) AS biggest_jump,
        (ARRAY_AGG(temp_bin_c ORDER BY avg_demand_mwh DESC))[1] AS peak_temp,
        (ARRAY_AGG(avg_demand_mwh ORDER BY temp_bin_c DESC))[1]
          - (ARRAY_AGG(avg_demand_mwh ORDER BY temp_bin_c ASC))[1]
            AS cold_to_hot_increase
    FROM dw.v_q1_demand_slope
), checks AS (
    SELECT 'Q1 peak average demand (MWh)' AS metric, ROUND(peak_avg_demand::numeric, 2) AS sql_result FROM q1
    UNION ALL SELECT 'Q1 biggest demand jump (MWh)', ROUND(biggest_jump::numeric, 2) FROM q1
    UNION ALL SELECT 'Q1 temperature at peak demand (°C)', peak_temp::numeric FROM q1
    UNION ALL SELECT 'Q1 demand increase (cold to hot, MWh)', ROUND(cold_to_hot_increase::numeric, 2) FROM q1
    UNION ALL SELECT 'Q2 biggest midday dip (MWh)', ROUND(MAX(midday_dip_mwh)::numeric, 2) FROM dw.v_q2_midday_dip
    UNION ALL SELECT 'Q2 average evening ramp demand (MWh)', ROUND(AVG(evening_ramp_avg_demand_mwh)::numeric, 2) FROM dw.v_q2_midday_dip
    UNION ALL SELECT 'Q3 peak hourly demand (MWh)', ROUND(MAX(max_demand_mwh)::numeric, 2) FROM dw.v_q3_peak_by_hour_weekend_holiday
    UNION ALL SELECT 'Q3 highest temperature-demand correlation', ROUND(MAX(temperature_demand_corr)::numeric, 2) FROM dw.v_q3_city_temp_demand_corr
)
SELECT metric, sql_result FROM checks ORDER BY metric;
SQL
```

Recorded results from the dashboard reconciliation:

| Metric | SQL result | Display |
|---|---:|---:|
| Q1 peak average demand (MWh) | 43,969.00 | 43.97K |
| Q1 biggest demand jump (MWh) | 2,689.27 | 2.69K |
| Q1 temperature at peak demand (°C) | 42 | 42.00 |
| Q1 demand increase, cold to hot (MWh) | 21,119.17 | 21.12K |
| Q2 biggest midday dip (MWh) | 6,993.62 | 6.99K |
| Q2 average evening ramp demand (MWh) | 28,948.05 | 28.95K |
| Q3 peak hourly demand (MWh) | 51,104.00 | 51.10K |
| Q3 highest temperature-demand correlation | 0.67 | 0.67 |

## Findings

- Demand rises from roughly 23K MWh below 16°C toward 44K MWh at 42°C; the largest bin-to-bin increase is about 2.7K MWh around 36°C. These are descriptive patterns, not causal estimates.
- Summer has the largest average midday dip in the recorded dashboard analysis, about 5.3K MWh.
- Fresno has the highest city-temperature/demand correlation (about 0.67); San Francisco has the lowest (about 0.55). The recorded peak hourly demand is about 51.1K MWh.

## Troubleshooting

- **Port 5432 is busy:** free the port before starting PostgreSQL.
- **Power BI on Windows cannot reach PostgreSQL in WSL:** check WSL localhost forwarding; if it is unavailable, use the WSL host address.
- **Password rejected:** use the PostgreSQL credentials that initialized the current data volume. Editing `POSTGRES_PASSWORD` in `.env` does not change an existing database password.
- **The `dw` views are missing or empty:** run the Kestra flow successfully, then refresh the view counts and dashboard.
- **Power BI requests a PostgreSQL provider:** install the prompted Npgsql/PostgreSQL provider and restart Power BI Desktop.

The dashboard uses Import mode, so refresh it after a successful warehouse load. The `.pbix` runs in Power BI Desktop, not in the Docker stack.
