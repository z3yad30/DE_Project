-- Read-only inspection of the pipeline result (no data is changed).
-- Run: docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < sql/10_inspect_warehouse.sql
-- In pgAdmin: open this file in Tools -> Query Tool and press F5.

-- 1. Row counts: the latest successful raw batch must match clean staging and the
--    warehouse; fact_city_temperature has seven rows (one per city) per clean hour.
WITH latest AS (
    SELECT log.batch_id
    FROM raw_data.ingestion_log AS log
    WHERE log.status = 'SUCCESS'
      AND EXISTS (
          SELECT 1
          FROM raw_data.raw_caiso_hourly AS raw
          WHERE raw._batch_id = log.batch_id
      )
    ORDER BY log.finished_at DESC NULLS LAST,
             log.started_at DESC NULLS LAST,
             log.batch_id DESC
    LIMIT 1
)
SELECT
    latest.batch_id,
    (SELECT COUNT(*) FROM raw_data.raw_caiso_hourly raw
     WHERE raw._batch_id = latest.batch_id) AS raw_rows,
    (SELECT COUNT(*) FROM clean_data.stg_caiso_clean clean
     WHERE clean._batch_id = latest.batch_id) AS clean_rows,
    (SELECT COUNT(*) FROM dw.dim_datetime) AS dim_datetime_rows,
    (SELECT COUNT(*) FROM dw.fact_demand) AS fact_demand_rows,
    (SELECT COUNT(*) FROM dw.fact_weather_weighted) AS fact_weather_rows,
    (SELECT COUNT(*) FROM dw.dim_city) AS dim_city_rows,
    (SELECT COUNT(*) FROM dw.fact_city_temperature) AS city_temperature_rows
FROM latest;

-- 2. Primary and foreign keys defined in the warehouse schema.
SELECT
    tc.table_name,
    tc.constraint_type,
    tc.constraint_name,
    string_agg(kcu.column_name, ', ' ORDER BY kcu.ordinal_position)
        AS columns,
    CASE WHEN tc.constraint_type = 'FOREIGN KEY' THEN (
        SELECT string_agg(
            ccu.table_name || '.' || ccu.column_name,
            ', ' ORDER BY ccu.table_name, ccu.column_name
        )
        FROM information_schema.constraint_column_usage ccu
        WHERE ccu.constraint_catalog = tc.constraint_catalog
          AND ccu.constraint_schema = tc.constraint_schema
          AND ccu.constraint_name = tc.constraint_name
    ) END AS referenced_columns
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
  ON kcu.constraint_catalog = tc.constraint_catalog
 AND kcu.constraint_schema = tc.constraint_schema
 AND kcu.constraint_name = tc.constraint_name
WHERE tc.constraint_schema = 'dw'
  AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')
GROUP BY
    tc.constraint_catalog,
    tc.constraint_schema,
    tc.table_name,
    tc.constraint_type,
    tc.constraint_name
ORDER BY tc.table_name, tc.constraint_type, tc.constraint_name;
