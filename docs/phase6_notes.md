# Phase 6: Dashboard, Documentation and Live Demo

## 1. Deliverables and where they are

| Required by the brief | File |
|---|---|
| Dashboard export (.pbix) | `docs/phase6/DE_Project_Dashboard.pbix` |
| Dashboard screenshots | `docs/phase6/ScreenShots/` |
| Presentation slides | `docs/phase6/DE_Project_Presentation.pptx` |
| README, `.env.example`, `.gitignore` | repository root |
| Live demo runbook | [DEMO.md](DEMO.md) (Part 6 covers the dashboard) |

## 2. Dashboard

Built in Power BI Desktop, 3 pages (one per analytical question), each with KPI cards, comparative charts and slicers. Every visual reads one of the six `dw` views created by `sql/06_views_q1.sql`, `sql/07_views_q2.sql` and `sql/08_views_q3.sql`, so a number on the dashboard can be reproduced with a SQL query.

| Page | Question | View | Visuals |
|---|---|---|---|
| Q1 Temperature vs Demand | When does demand start rising with temperature? | `dw.v_q1_demand_by_temp_bin`, `dw.v_q1_demand_slope` | Combo chart of average demand per temperature bin, column chart of the step-up from the previous bin, KPI cards |
| Q2 Daily Load Shape | What does the daily load shape look like by season? | `dw.v_q2_load_shape_by_year_season_hour`, `dw.v_q2_midday_dip` | Line chart by hour and season, midday dip by season, `year` and `season` slicers, KPI cards |
| Q3 Cities and Peak Hours | Which cities and calendar patterns are most temperature-sensitive? | `dw.v_q3_city_temp_demand_corr`, `dw.v_q3_peak_by_hour_weekend_holiday` | Bar chart of temperature-demand correlation per city, weekend/hour matrix, KPI cards |

### Connect Power BI to PostgreSQL

1. Start the stack and run the flow once: `docker compose up -d`, then execute `de_project` / `caiso_pipeline` in Kestra.
2. Power BI Desktop: **Get data -> PostgreSQL database**. Server `localhost:5432`, database = `POSTGRES_DB` from `.env`, mode Import, credentials from `.env`.
3. Select the six views listed above (schema `dw`).
4. Open `docs/phase6/DE_Project_Dashboard.pbix` and use **Transform data -> Data source settings** to point it at your own server if needed, then **Refresh**.

The `.pbix` stores no password. Never commit credentials.

### Run the dashboard on your own machine

1. From the repository root, copy `.env.example` to `.env`. Set `KAGGLE_USERNAME` and `KAGGLE_KEY`, and change the example passwords. Generate the Kestra secrets:

   ```bash
   cp .env.example .env
   # Edit .env with your Kaggle credentials and passwords.
   ./scripts/make_kestra_secrets.sh
   ```

2. Start the stack and build the pipeline image:

   ```bash
   docker compose up -d --build
   ```

   Starting the stack does not load the dataset. Open `http://localhost:8085`, sign in using `KESTRA_ADMIN_EMAIL` and `KESTRA_ADMIN_PASSWORD` from `.env`, then execute the `de_project` / `caiso_pipeline` flow and wait for it to succeed.

3. Confirm the pipeline created rows in all six dashboard views:

   ```bash
   set -a; . ./.env; set +a
   docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -P pager=off <<'SQL'
   SELECT 'dw.v_q1_demand_by_temp_bin' AS view_name, COUNT(*) FROM dw.v_q1_demand_by_temp_bin
   UNION ALL SELECT 'dw.v_q1_demand_slope', COUNT(*) FROM dw.v_q1_demand_slope
   UNION ALL SELECT 'dw.v_q2_load_shape_by_year_season_hour', COUNT(*) FROM dw.v_q2_load_shape_by_year_season_hour
   UNION ALL SELECT 'dw.v_q2_midday_dip', COUNT(*) FROM dw.v_q2_midday_dip
   UNION ALL SELECT 'dw.v_q3_city_temp_demand_corr', COUNT(*) FROM dw.v_q3_city_temp_demand_corr
   UNION ALL SELECT 'dw.v_q3_peak_by_hour_weekend_holiday', COUNT(*) FROM dw.v_q3_peak_by_hour_weekend_holiday;
   SQL
   ```

   Each view should have a nonzero row count.

4. Open `docs/phase6/DE_Project_Dashboard.pbix` in Power BI Desktop. Go to **Transform data -> Data source settings**, select the PostgreSQL source, and choose **Change Source**. Set **Server** to `localhost:5432` and **Database** to the value of `POSTGRES_DB` in `.env`. Under **Edit Permissions -> Database**, enter `POSTGRES_USER` and `POSTGRES_PASSWORD` from `.env`. Choose **Close & Apply**, then **Refresh**. If Power BI prompts for the Npgsql/PostgreSQL connector, install the prompted provider and restart Power BI Desktop.

5. Run the reconciliation SQL below and compare the results with the dashboard cards and the [reconciliation table](#numeric-reconciliation).

#### Troubleshooting

- **Port 5432 is busy:** PostgreSQL publishes host port `5432`; stop the other service using that port before starting this stack.
- **Power BI on Windows cannot reach PostgreSQL running in WSL:** `localhost:5432` is the expected address when WSL localhost forwarding is available. Check that the Compose stack is running and that Windows can reach the published WSL port; if forwarding is unavailable, connect to the WSL host address instead.
- **Power BI reports a wrong password:** Re-enter `POSTGRES_USER` and `POSTGRES_PASSWORD` from the `.env` used to initialize the database. Changing `POSTGRES_PASSWORD` in `.env` does not change the password in an already-initialized PostgreSQL data volume.
- **The `dw` schema or views are missing / row counts are zero:** The flow has not completed its load. Execute `de_project` / `caiso_pipeline` in Kestra and rerun the count query after it succeeds.

### Numeric reconciliation

The brief requires every dashboard metric to match the SQL result. This query calculates the KPI values recorded in the table from the six `dw` views:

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
    UNION ALL SELECT 'Q1 demand increase (cold → hot, MWh)', ROUND(cold_to_hot_increase::numeric, 2) FROM q1
    UNION ALL SELECT 'Q2 biggest midday dip (MWh)', ROUND(MAX(midday_dip_mwh)::numeric, 2) FROM dw.v_q2_midday_dip
    UNION ALL SELECT 'Q2 average evening ramp demand (MWh)', ROUND(AVG(evening_ramp_avg_demand_mwh)::numeric, 2) FROM dw.v_q2_midday_dip
    UNION ALL SELECT 'Q3 peak hourly demand (MWh)', ROUND(MAX(max_demand_mwh)::numeric, 2) FROM dw.v_q3_peak_by_hour_weekend_holiday
    UNION ALL SELECT 'Q3 highest temperature-demand correlation', ROUND(MAX(temperature_demand_corr)::numeric, 2) FROM dw.v_q3_city_temp_demand_corr
)
SELECT metric, sql_result FROM checks ORDER BY metric;
SQL
```

Record the checks you actually made here (metric, SQL result, dashboard value):

| Metric | SQL result | Dashboard value | Match |
|---|---|---|---|
| Q1 peak average demand (MWh) | 43,969.00 | 43.97K | yes |
| Q1 biggest demand jump (MWh) | 2,689.27 | 2.69K | yes |
| Q1 temperature at peak demand (°C) | 42 | 42.00 | yes |
| Q1 demand increase (cold → hot, MWh) | 21,119.17 | 21.12K | yes |
| Q2 biggest midday dip (MWh) | 6,993.62 | 6.99K | yes |
| Q2 average evening ramp demand (MWh) | 28,948.05 | 28.95K | yes |
| Q3 peak hourly demand (MWh) | 51,104.00 | 51.10K | yes |
| Q3 highest temperature-demand correlation | 0.67 | 0.67 | yes |

## 3. Insights

These are the findings in the presentation. Confirm each one against the views before the demo.

1. **Demand climbs fast above about 16 degC.** It stays near 23K MWh below roughly 16 degC and rises toward 44K MWh at 42 degC. The largest step-up between bins is about 2.7K MWh around 36 degC, a clear air-conditioning signal.
2. **Summer evenings are the pressure point.** Summer has the highest demand and the largest midday dip (about 5.3K MWh on average). The evening peak is around 7 PM, when solar output fades and people are home.
3. **Inland cities are more temperature-sensitive.** San Francisco has the lowest correlation (about 0.55). Weekdays are higher than weekends at 11 AM (about 25.3K vs 22.5K MWh). The highest hourly demand recorded is about 51.1K MWh.

Possible uses: heat-wave preparation, time-of-use pricing, solar and battery planning, different strategies for inland and coastal cities.

## 4. One-command reproducibility

From a clean machine: clone, `cp .env.example .env`, set the Kaggle credentials, `./scripts/make_kestra_secrets.sh`, then `docker compose up -d --build`. The full steps are in the README. The dashboard is a desktop file, so it is not part of `docker compose`; it connects to the PostgreSQL container on `localhost:5432`.

## 5. Known limitations (be upfront about these)

- Power BI Desktop runs on Windows. The `.pbix` cannot be opened in the Docker stack, and nobody can see the dashboard without the file or the screenshots.
- The dashboard imports the data. After a new pipeline run, press **Refresh**.
- Kestra UI screenshots (topology, green run, failed step) from Phase 5 must be in `docs/` before submission.
- The architecture image `docs/architecture_phase2.png` still shows the Phase 2 state. Replace it with the final diagram (Extraction, Ingestion, Cleaning, PostgreSQL star schema, SQL quality checks, Kestra, Power BI).
- Only the tools in the repository are claimed. No Kafka, dbt, Spark or cloud warehouse is used.

## 6. Final checklist before the demo

- [ ] `docs/phase6/DE_Project_Dashboard.pbix`, `DE_Project_Presentation.pptx` and `ScreenShots/` are committed
- [ ] Dashboard screenshots show all 3 pages
- [ ] Reconciliation table above is filled in
- [ ] Final architecture diagram replaces the Phase 2 one
- [ ] Kestra screenshots added (Phase 5 deliverable)
- [ ] Team table in the README lists Phase 4-6 work per person
- [ ] AI usage statement in the README is accurate (the brief asks for it to be highlighted)
- [ ] Every member can explain the architecture and answer questions on any phase
- [ ] Clean-machine test: fresh clone, `docker compose up -d --build`, flow runs green
- [ ] `git status` clean, nothing secret committed (`.env` stays ignored)
