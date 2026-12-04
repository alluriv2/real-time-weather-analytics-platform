"""Build the gold tables the API and dashboard read, from silver.weather.

Runs every GOLD_INTERVAL_SECONDS and refreshes two tables:

gold.weather_latest
    One row per station: its newest silver reading, with the columns the
    API already serves (pressure in hPa). A value flagged out of range
    in silver is shown as empty instead of the faulty number. A row only
    changes when the reading changes, so updated_at keeps meaning "the
    pipeline last delivered new data" for the API's freshness check.

gold.weather_aggregates
    The same four windows and bucket sizes as the live aggregator (day by
    minute, week by 5 minutes, month by 15 minutes, year by hour),
    computed from silver. Values flagged out of range are left out of
    averages and sums; the rest of that reading still counts. The table
    is rebuilt in one transaction, so readers never see a partial set.
"""
import sys
import time

import psycopg

from weather_platform.config import GOLD_INTERVAL_SECONDS, POSTGRES_V2_CONFIG
from weather_platform.medallion.schema import create_medallion_schema


def clean(column, alias="w"):
    """The column's value, or NULL when silver flagged it out of range."""
    return (
        f"CASE WHEN 'out_of_range:{column}' = ANY({alias}.quality_flags) "
        f"THEN NULL ELSE {alias}.{column} END"
    )


# ---------------------------------------------------------
# Latest conditions
# ---------------------------------------------------------

LATEST_COLUMNS = (
    # (gold column, silver expression)
    ("temperature", clean("temps_avg_f")),
    ("wind_speed", clean("vel_avg_mph")),
    ("wind_direction", clean("dir_avg_deg")),
    ("humidity", clean("hum_avg_pct")),
    (
        "pressure",
        "CASE WHEN 'out_of_range:pres_avg_pa' = ANY(w.quality_flags) "
        "THEN NULL ELSE w.pres_avg_hpa END",
    ),
    ("lux", clean("lux_avg_lx")),
    ("rain_inches", clean("rain_inc_in")),
)

_latest_names = [name for name, _ in LATEST_COLUMNS]

LATEST_SQL = (
    "INSERT INTO gold.weather_latest (station, dt, "
    + ", ".join(_latest_names)
    + ", updated_at)\n"
    + "SELECT DISTINCT ON (w.station) w.station, w.dt, "
    + ", ".join(f"{expr} AS {name}" for name, expr in LATEST_COLUMNS)
    + ", CURRENT_TIMESTAMP\n"
    + "FROM silver.weather AS w\n"
    + "ORDER BY w.station, w.dt DESC\n"
    + "ON CONFLICT (station) DO UPDATE SET dt = EXCLUDED.dt, "
    + ", ".join(f"{name} = EXCLUDED.{name}" for name in _latest_names)
    + ", updated_at = CURRENT_TIMESTAMP\n"
    # Move forward only, and only when something actually changed.
    + "WHERE EXCLUDED.dt > gold.weather_latest.dt\n"
    + "   OR (EXCLUDED.dt = gold.weather_latest.dt AND ("
    + ", ".join(f"EXCLUDED.{n}" for n in _latest_names)
    + ") IS DISTINCT FROM ("
    + ", ".join(f"gold.weather_latest.{n}" for n in _latest_names)
    + "));"
)


# ---------------------------------------------------------
# Trend aggregates
# ---------------------------------------------------------

# (window name, bucket expression, how far back from the newest reading)
WINDOWS = (
    ("day", "DATE_TRUNC('minute', w.dt)", "1 day"),
    (
        "week",
        "DATE_BIN(INTERVAL '5 minutes', w.dt, TIMESTAMP '2000-01-01 00:00:00')",
        "7 days",
    ),
    (
        "month",
        "DATE_BIN(INTERVAL '15 minutes', w.dt, TIMESTAMP '2000-01-01 00:00:00')",
        "30 days",
    ),
    ("year", "DATE_TRUNC('hour', w.dt)", "365 days"),
)

# (gold column, aggregate function); every value excludes flagged readings
AGGREGATE_COLUMNS = (
    ("vel_avg_mph", "AVG"),
    ("temps_avg_f", "AVG"),
    ("tempb_avg_f", "AVG"),
    ("hum_avg_pct", "AVG"),
    ("pres_avg_pa", "AVG"),
    ("lux_avg_lx", "AVG"),
    ("rain_inc_in", "SUM"),
)


def window_select(name, bucket, span):
    measures = ",\n        ".join(
        f"{func}({clean(column)}) AS {column}"
        for column, func in AGGREGATE_COLUMNS
    )
    return f"""
    SELECT
        '{name}'::TEXT AS window_name,
        {bucket} AS bucket_ts,
        w.station,
        {measures},
        CURRENT_TIMESTAMP AS updated_at
    FROM silver.weather AS w
    CROSS JOIN latest AS l
    WHERE w.dt BETWEEN l.max_dt - INTERVAL '{span}' AND l.max_dt
    GROUP BY {bucket}, w.station"""


AGGREGATES_SQL = (
    "WITH latest AS (SELECT MAX(dt) AS max_dt FROM silver.weather)\n"
    "INSERT INTO gold.weather_aggregates (window_name, bucket_ts, station, "
    + ", ".join(column for column, _ in AGGREGATE_COLUMNS)
    + ", updated_at)"
    + "\n    UNION ALL".join(window_select(*window) for window in WINDOWS)
    + ";"
)


# ---------------------------------------------------------
# Refresh
# ---------------------------------------------------------

def refresh_latest(conn):
    try:
        with conn.cursor() as cur:
            cur.execute(LATEST_SQL)
            changed = cur.rowcount
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise


def refresh_aggregates(conn):
    """Replace all aggregates in one transaction."""
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM gold.weather_aggregates;")
            cur.execute(AGGREGATES_SQL)
            rows = cur.rowcount
        conn.commit()
        return rows
    except Exception:
        conn.rollback()
        raise


def refresh_gold(conn):
    changed = refresh_latest(conn)
    rows = refresh_aggregates(conn)
    return changed, rows


def main():
    print(f"Gold refresh every {GOLD_INTERVAL_SECONDS:g}s")
    while True:
        try:
            with psycopg.connect(**POSTGRES_V2_CONFIG) as conn:
                create_medallion_schema(conn)
                while True:
                    started = time.monotonic()
                    changed, rows = refresh_gold(conn)
                    print(
                        f"Gold refreshed: {changed} station(s) updated in "
                        f"weather_latest, {rows} aggregate row(s) in "
                        f"{time.monotonic() - started:.1f}s"
                    )
                    sys.stdout.flush()
                    time.sleep(GOLD_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            print("\nGold refresh stopped by user.")
            return
        except Exception as exc:
            print(f"Gold refresh failed, will retry: {exc}")
            sys.stdout.flush()
            time.sleep(GOLD_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
