import os

from dotenv import load_dotenv


# ---------------------------------------------------------
# Load environment variables
# ---------------------------------------------------------

load_dotenv()


# ---------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------

POSTGRES_CONFIG = {
    "host": os.getenv(
        "POSTGRES_HOST",
        "localhost",
    ),
    "port": int(
        os.getenv(
            "POSTGRES_PORT",
            "5433",
        )
    ),
    "dbname": os.getenv(
        "POSTGRES_DB",
        "weather_db",
    ),
    "user": os.getenv(
        "POSTGRES_USER",
        "weather_user",
    ),
    "password": os.getenv(
        "POSTGRES_PASSWORD",
        "weather_password",
    ),
}


# ---------------------------------------------------------
# PostgreSQL v2 (medallion pipeline)
# ---------------------------------------------------------
# Credentials default to the live database's values so .env needs
# no new secrets; only the host and port differ.

POSTGRES_V2_CONFIG = {
    "host": os.getenv(
        "POSTGRES_V2_HOST",
        "postgres-v2",
    ),
    "port": int(
        os.getenv(
            "POSTGRES_V2_PORT",
            "5432",
        )
    ),
    "dbname": os.getenv(
        "POSTGRES_V2_DB",
        POSTGRES_CONFIG["dbname"],
    ),
    "user": os.getenv(
        "POSTGRES_V2_USER",
        POSTGRES_CONFIG["user"],
    ),
    "password": os.getenv(
        "POSTGRES_V2_PASSWORD",
        POSTGRES_CONFIG["password"],
    ),
}


# ---------------------------------------------------------
# Weather Stations
# ---------------------------------------------------------

WAVERLY_STATION = os.getenv(
    "WAVERLY_STATION",
    "wx_waverly",
)

EAST_STREET_STATION = os.getenv(
    "EAST_STREET_STATION",
    "wx_east_st",
)


STATION_URLS = {
    WAVERLY_STATION: os.getenv(
        "WAVERLY_STATION_URL",
        "https://tylerconlon.com/wx/logs/wx_waverly/",
    ),
    EAST_STREET_STATION: os.getenv(
        "EAST_STREET_STATION_URL",
        "https://tylerconlon.com/wx/logs/wx_east_st/",
    ),
}


# ---------------------------------------------------------
# FastAPI
# ---------------------------------------------------------

API_HOST = os.getenv(
    "API_HOST",
    "127.0.0.1",
)

API_PORT = int(
    os.getenv(
        "API_PORT",
        "8000",
    )
)

API_BASE_URL = os.getenv(
    "API_BASE_URL",
    f"http://{API_HOST}:{API_PORT}",
)

# Tables the API reads. The defaults are the live tables; the medallion
# API (api-v2) points these at the gold and ops schemas instead.
API_LATEST_TABLE = os.getenv(
    "API_LATEST_TABLE",
    "weather_latest",
)

API_AGGREGATES_TABLE = os.getenv(
    "API_AGGREGATES_TABLE",
    "weather_aggregates",
)

API_INGESTION_STATE_TABLE = os.getenv(
    "API_INGESTION_STATE_TABLE",
    "ingestion_state",
)

# "legacy": /ingestion-status reports the old watermark table.
# "medallion": it reports the medallion pipeline's progress instead.
API_INGESTION_STATUS_MODE = os.getenv(
    "API_INGESTION_STATUS_MODE",
    "legacy",
)


# ---------------------------------------------------------
# Dash
# ---------------------------------------------------------

DASH_HOST = os.getenv(
    "DASH_HOST",
    "127.0.0.1",
)

DASH_PORT = int(
    os.getenv(
        "DASH_PORT",
        "8050",
    )
)


# ---------------------------------------------------------
# Kafka
# ---------------------------------------------------------

KAFKA_BOOTSTRAP_SERVERS = os.getenv(
    "KAFKA_BOOTSTRAP_SERVERS",
    "localhost:9092",
)

KAFKA_TOPIC = os.getenv(
    "KAFKA_TOPIC",
    "raw_weather_events_python",
)

KAFKA_CLIENT_ID = os.getenv(
    "KAFKA_CLIENT_ID",
    "weather-producer",
)

KAFKA_CONSUMER_GROUP = os.getenv(
    "KAFKA_CONSUMER_GROUP",
    "weather-postgres-consumer",
)

CONSUMER_BATCH_SIZE = max(
    1,
    int(os.getenv("CONSUMER_BATCH_SIZE", "1000")),
)

CONSUMER_BATCH_TIMEOUT_SECONDS = max(
    0.1,
    float(os.getenv("CONSUMER_BATCH_TIMEOUT_SECONDS", "1.0")),
)

# Exit (so Docker restarts the container) if the consumer holds no
# partition assignment for this long. Catches a consumer that has dropped
# out of its group but is still running.
CONSUMER_STALL_TIMEOUT_SECONDS = max(
    30.0,
    float(os.getenv("CONSUMER_STALL_TIMEOUT_SECONDS", "300")),
)


# ---------------------------------------------------------
# Medallion pipeline (Kafka)
# ---------------------------------------------------------
# The raw producer sends every station log line, unchanged, to its own
# topic. Only the bronze consumer reads it, under its own consumer group,
# so the live producer, topic and consumer are unaffected.

MEDALLION_RAW_TOPIC = os.getenv(
    "MEDALLION_RAW_TOPIC",
    "weather-raw-v2",
)

# Pause between station files during the one-off backfill, to be gentle
# with the station server.
MEDALLION_BACKFILL_FILE_PAUSE_SECONDS = max(
    0.0,
    float(os.getenv("MEDALLION_BACKFILL_FILE_PAUSE_SECONDS", "0.5")),
)

MEDALLION_CONSUMER_GROUP = os.getenv(
    "MEDALLION_CONSUMER_GROUP",
    "weather-bronze-v2",
)

# Silver transform: how many bronze lines per transaction, and how long
# to wait between passes once caught up.
SILVER_BATCH_SIZE = max(
    1,
    int(os.getenv("SILVER_BATCH_SIZE", "5000")),
)

SILVER_INTERVAL_SECONDS = max(
    1.0,
    float(os.getenv("SILVER_INTERVAL_SECONDS", "30")),
)

# Gold refresh: seconds between rebuilds of the gold tables.
GOLD_INTERVAL_SECONDS = max(
    1.0,
    float(os.getenv("GOLD_INTERVAL_SECONDS", "60")),
)

# /health/data reports unhealthy when the newest write to weather_latest
# is older than this.
DATA_STALE_SECONDS = max(
    60,
    int(os.getenv("DATA_STALE_SECONDS", "1800")),
)

KAFKA_PARTITION = int(
    os.getenv(
        "KAFKA_PARTITION",
        "0",
    )
)

KAFKA_START_OFFSET = int(
    os.getenv(
        "KAFKA_START_OFFSET",
        "0",
    )
)

PRODUCER_POLL_SECONDS = int(
    os.getenv(
        "PRODUCER_POLL_SECONDS",
        "120",
    )
)

RECONCILIATION_LOOKBACK_DAYS = int(
    os.getenv(
        "RECONCILIATION_LOOKBACK_DAYS",
        "2",
    )
)
