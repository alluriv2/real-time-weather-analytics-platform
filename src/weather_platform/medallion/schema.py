"""Create the medallion schemas and tables on postgres-v2.

Every statement is idempotent, so this module can run on every start.

Layers:
    bronze  station log lines, exactly as written (append-only)
    silver  cleaned, typed, one row per (station, dt), plus rejects
    gold    tables shaped for the API and dashboard
    ops     pipeline bookkeeping (watermarks and checkpoints)
"""
import psycopg

from weather_platform.config import POSTGRES_V2_CONFIG


SCHEMAS = ("bronze", "silver", "gold", "ops")


# ---------------------------------------------------------
# Bronze
# ---------------------------------------------------------

BRONZE_SQL = (
    """
    CREATE TABLE IF NOT EXISTS bronze.weather_raw (
        id BIGSERIAL PRIMARY KEY,

        -- The line exactly as it appears in the station's log file.
        -- raw_bytes is used only when the line is not valid UTF-8 text
        -- or contains a NUL byte, which a TEXT column cannot hold.
        raw_line TEXT,
        raw_bytes BYTEA,

        -- Where the line came from (describes the line, never changes it)
        station TEXT NOT NULL,
        source_file TEXT NOT NULL,
        line_number BIGINT NOT NULL,
        ingestion_mode TEXT NOT NULL,
        published_at TIMESTAMPTZ,

        kafka_topic TEXT,
        kafka_partition INTEGER,
        kafka_offset BIGINT,
        ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),

        -- Each source line is stored once, however often it is sent.
        UNIQUE (station, source_file, line_number),
        CHECK (raw_line IS NOT NULL OR raw_bytes IS NOT NULL)
    );
    """,
)


# ---------------------------------------------------------
# Silver
# ---------------------------------------------------------

SILVER_SQL = (
    """
    CREATE TABLE IF NOT EXISTS silver.weather (
        station TEXT NOT NULL,
        dt TIMESTAMP NOT NULL,

        vel_avg_mph DOUBLE PRECISION,
        vel_min_mph DOUBLE PRECISION,
        vel_max_mph DOUBLE PRECISION,
        dir_avg_deg BIGINT,

        temps_avg_f DOUBLE PRECISION,
        temps_min_f DOUBLE PRECISION,
        temps_max_f DOUBLE PRECISION,

        tempb_avg_f DOUBLE PRECISION,
        tempb_min_f DOUBLE PRECISION,
        tempb_max_f DOUBLE PRECISION,

        hum_avg_pct DOUBLE PRECISION,
        hum_min_pct DOUBLE PRECISION,
        hum_max_pct DOUBLE PRECISION,

        pres_avg_pa BIGINT,
        pres_min_pa BIGINT,
        pres_max_pa BIGINT,
        pres_avg_hpa DOUBLE PRECISION
            GENERATED ALWAYS AS (pres_avg_pa / 100.0) STORED,

        lux_avg_lx BIGINT,
        lux_min_lx BIGINT,
        lux_max_lx BIGINT,

        rain_inc_count BIGINT,
        rain_inc_in DOUBLE PRECISION,

        uptime_seconds BIGINT,
        millis BIGINT,
        node_ip TEXT,
        wifi_ssid TEXT,
        hostname TEXT,

        server_rmt_ip TEXT,
        server_svr_dt TIMESTAMP,

        -- Lineage and data quality
        bronze_id BIGINT NOT NULL REFERENCES bronze.weather_raw (id),
        ingestion_mode TEXT,
        quality_flags TEXT[] NOT NULL DEFAULT '{}',
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

        PRIMARY KEY (station, dt)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_silver_weather_dt
    ON silver.weather (dt);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_silver_weather_station_dt
    ON silver.weather (station, dt DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS silver.weather_rejects (
        bronze_id BIGINT PRIMARY KEY REFERENCES bronze.weather_raw (id),
        reason TEXT NOT NULL,
        rejected_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    """,
)


# ---------------------------------------------------------
# Gold (same shape as the live tables, so the API is unchanged)
# ---------------------------------------------------------

GOLD_SQL = (
    """
    CREATE TABLE IF NOT EXISTS gold.weather_latest (
        station TEXT PRIMARY KEY,
        dt TIMESTAMP NOT NULL,

        temperature DOUBLE PRECISION,
        wind_speed DOUBLE PRECISION,
        wind_direction DOUBLE PRECISION,
        humidity DOUBLE PRECISION,
        pressure DOUBLE PRECISION,
        lux DOUBLE PRECISION,
        rain_inches DOUBLE PRECISION,

        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS gold.weather_aggregates (
        window_name TEXT NOT NULL,
        bucket_ts TIMESTAMP NOT NULL,
        station TEXT NOT NULL,

        vel_avg_mph DOUBLE PRECISION,
        temps_avg_f DOUBLE PRECISION,
        tempb_avg_f DOUBLE PRECISION,
        hum_avg_pct DOUBLE PRECISION,
        pres_avg_pa DOUBLE PRECISION,
        lux_avg_lx DOUBLE PRECISION,
        rain_inc_in DOUBLE PRECISION,

        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

        PRIMARY KEY (window_name, bucket_ts, station)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_gold_weather_aggregates_lookup
    ON gold.weather_aggregates (window_name, station, bucket_ts);
    """,
)


# ---------------------------------------------------------
# Ops
# ---------------------------------------------------------

OPS_SQL = (
    """
    CREATE TABLE IF NOT EXISTS ops.ingestion_state (
        station TEXT PRIMARY KEY,
        source_latest_ts TIMESTAMP,
        producer_latest_ts TIMESTAMP,
        consumer_latest_ts TIMESTAMP,
        database_latest_ts TIMESTAMP,
        kafka_partition INTEGER,
        kafka_offset BIGINT,
        status TEXT NOT NULL DEFAULT 'unknown',
        last_reconciliation_at TIMESTAMP,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ops.transform_state (
        layer TEXT PRIMARY KEY,
        last_bronze_id BIGINT NOT NULL DEFAULT 0,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ops.source_checkpoint (
        station TEXT PRIMARY KEY,
        source_file TEXT NOT NULL,
        lines_published BIGINT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    """,
    """
    INSERT INTO ops.transform_state (layer)
    VALUES ('silver')
    ON CONFLICT (layer) DO NOTHING;
    """,
)


def schema_statements():
    """Every DDL statement, in dependency order."""
    statements = [
        f"CREATE SCHEMA IF NOT EXISTS {name};" for name in SCHEMAS
    ]
    statements.extend(BRONZE_SQL)
    statements.extend(SILVER_SQL)
    statements.extend(GOLD_SQL)
    statements.extend(OPS_SQL)
    return statements


def create_medallion_schema(conn):
    """Create all schemas and tables in one transaction."""
    try:
        with conn.cursor() as cur:
            for statement in schema_statements():
                cur.execute(statement)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def main():
    with psycopg.connect(**POSTGRES_V2_CONFIG) as conn:
        create_medallion_schema(conn)
    print("Medallion schemas ready: " + ", ".join(SCHEMAS))


if __name__ == "__main__":
    main()
