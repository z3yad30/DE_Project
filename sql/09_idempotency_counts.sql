-- Idempotency proof: run this before and after re-running the pipeline on the
-- same dataset. Every warehouse count and the duplicate checks must be
-- identical; only raw_data.ingestion_log gains one audit row (status SKIPPED).
SELECT 'raw_data.raw_caiso_hourly' AS table_name, COUNT(*) AS row_count FROM raw_data.raw_caiso_hourly
UNION ALL SELECT 'raw_data.ingestion_log', COUNT(*) FROM raw_data.ingestion_log
UNION ALL SELECT 'clean_data.stg_caiso_clean', COUNT(*) FROM clean_data.stg_caiso_clean
UNION ALL SELECT 'dw.dim_datetime', COUNT(*) FROM dw.dim_datetime
UNION ALL SELECT 'dw.dim_holiday', COUNT(*) FROM dw.dim_holiday
UNION ALL SELECT 'dw.dim_city', COUNT(*) FROM dw.dim_city
UNION ALL SELECT 'dw.fact_demand', COUNT(*) FROM dw.fact_demand
UNION ALL SELECT 'dw.fact_weather_weighted', COUNT(*) FROM dw.fact_weather_weighted
UNION ALL SELECT 'dw.fact_city_temperature', COUNT(*) FROM dw.fact_city_temperature
ORDER BY table_name;

-- Duplicate checks on the warehouse (all three must be 0).
SELECT 'duplicate datetime_utc in dw.dim_datetime' AS check_name,
       COUNT(*) - COUNT(DISTINCT datetime_utc) AS duplicates
FROM dw.dim_datetime
UNION ALL
SELECT 'duplicate datetime_id in dw.fact_demand',
       COUNT(*) - COUNT(DISTINCT datetime_id)
FROM dw.fact_demand
UNION ALL
SELECT 'duplicate (datetime_id, city_id) in dw.fact_city_temperature',
       COUNT(*) - COUNT(DISTINCT (datetime_id, city_id))
FROM dw.fact_city_temperature;

-- Content fingerprint: unchanged after a re-run on the same data.
SELECT ROUND(SUM(demand_mwh)) AS total_demand_mwh,
       MIN(d.datetime_utc) AS first_hour_utc,
       MAX(d.datetime_utc) AS last_hour_utc
FROM dw.fact_demand AS f
JOIN dw.dim_datetime AS d USING (datetime_id);

-- Ingestion history: one SUCCESS row per distinct file, SKIPPED for repeats.
SELECT status, rows_fetched, rows_loaded, source_file, started_at
FROM raw_data.ingestion_log
ORDER BY started_at;
