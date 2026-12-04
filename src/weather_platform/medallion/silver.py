"""Clean and organize bronze lines into silver.weather.

Runs in a loop. Each pass reads bronze rows past the silver checkpoint
(ops.transform_state, layer 'silver'), and for each raw line:

    * parses the JSON;
    * rejects lines that cannot become a reading (blank, not JSON, not an
      object, no readable timestamp, no station) into silver.weather_rejects,
      with the reason; the original line stays in bronze;
    * extracts typed columns, flagging values that are not numbers;
    * stores the wind sensor's calm code (-1) as "no direction";
    * flags readings outside realistic ranges (kept, not dropped);
    * keeps one row per (station, dt); when a reading appears twice, the
      later bronze line wins.

Each batch writes silver rows, rejects and the checkpoint in one
transaction, so a crash never leaves silver half-updated and a rerun
never double-counts. Reset the checkpoint to 0 to rebuild silver from
bronze.
"""
import json
import math
import sys
import time

import psycopg

from weather_platform.config import (
    POSTGRES_V2_CONFIG,
    SILVER_BATCH_SIZE,
    SILVER_INTERVAL_SECONDS,
)
from weather_platform.consumer import parse_dt
from weather_platform.medallion.schema import create_medallion_schema


# ---------------------------------------------------------
# Columns
# ---------------------------------------------------------

FLOAT_COLUMNS = (
    "vel_avg_mph", "vel_min_mph", "vel_max_mph",
    "temps_avg_f", "temps_min_f", "temps_max_f",
    "tempb_avg_f", "tempb_min_f", "tempb_max_f",
    "hum_avg_pct", "hum_min_pct", "hum_max_pct",
    "rain_inc_in",
)

INT_COLUMNS = (
    "dir_avg_deg",
    "pres_avg_pa", "pres_min_pa", "pres_max_pa",
    "lux_avg_lx", "lux_min_lx", "lux_max_lx",
    "rain_inc_count",
)

NODE_INT_COLUMNS = {
    "uptime_seconds": "uptime_seconds",
    "millis": "millis",
}

NODE_TEXT_COLUMNS = {
    "node_ip": "ip",
    "wifi_ssid": "wifi_ssid",
    "hostname": "hostname",
}

SILVER_COLUMNS = (
    ("station", "dt")
    + FLOAT_COLUMNS
    + INT_COLUMNS
    + tuple(NODE_INT_COLUMNS)
    + tuple(NODE_TEXT_COLUMNS)
    + ("server_rmt_ip", "server_svr_dt")
    + ("bronze_id", "ingestion_mode", "quality_flags")
)


# Sensor code for "calm, no wind direction".
CALM_DIRECTION = -1


# ---------------------------------------------------------
# Quality rules (flag, never drop)
# ---------------------------------------------------------

RANGE_RULES = (
    ("hum", ("hum_avg_pct", "hum_min_pct", "hum_max_pct"), 0, 100),
    ("pres", ("pres_avg_pa", "pres_min_pa", "pres_max_pa"), 87000, 108500),
    ("temps", ("temps_avg_f", "temps_min_f", "temps_max_f"), -60, 140),
    ("tempb", ("tempb_avg_f", "tempb_min_f", "tempb_max_f"), -60, 140),
    ("vel", ("vel_avg_mph", "vel_min_mph", "vel_max_mph"), 0, 200),
    ("dir", ("dir_avg_deg",), 0, 360),
    ("lux", ("lux_avg_lx", "lux_min_lx", "lux_max_lx"), 0, None),
    ("rain", ("rain_inc_in", "rain_inc_count"), 0, None),
)

MIN_MAX_PAIRS = (
    ("vel", "vel_min_mph", "vel_max_mph"),
    ("temps", "temps_min_f", "temps_max_f"),
    ("tempb", "tempb_min_f", "tempb_max_f"),
    ("hum", "hum_min_pct", "hum_max_pct"),
    ("pres", "pres_min_pa", "pres_max_pa"),
    ("lux", "lux_min_lx", "lux_max_lx"),
)


def quality_flags(record, flags):
    """Append range and min/max flags for one record."""
    for name, columns, low, high in RANGE_RULES:
        for column in columns:
            value = record.get(column)
            if value is None:
                continue
            if (low is not None and value < low) or (
                high is not None and value > high
            ):
                flags.append(f"out_of_range:{column}")
    for name, low_col, high_col in MIN_MAX_PAIRS:
        low, high = record.get(low_col), record.get(high_col)
        if low is not None and high is not None and low > high:
            flags.append(f"min_above_max:{name}")
    return flags


# ---------------------------------------------------------
# Value conversion
# ---------------------------------------------------------

def to_number(value, column, flags, integer=False):
    """Convert a JSON value to a number, or None with a flag."""
    if value is None:
        return None
    if isinstance(value, bool):
        flags.append(f"not_numeric:{column}")
        return None
    if isinstance(value, (int, float)):
        number = value
    elif isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            flags.append(f"not_numeric:{column}")
            return None
    else:
        flags.append(f"not_numeric:{column}")
        return None

    if isinstance(number, float) and not math.isfinite(number):
        flags.append(f"not_numeric:{column}")
        return None

    if integer:
        return int(round(number))
    return float(number)


def to_text(value):
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


# ---------------------------------------------------------
# One bronze line -> silver record or reject
# ---------------------------------------------------------

def line_text(raw_line, raw_bytes):
    if raw_line is not None:
        return raw_line
    if raw_bytes is not None:
        try:
            text = bytes(raw_bytes).decode("utf-8")
        except UnicodeDecodeError:
            return None
        return text.replace("\x00", "")
    return None


def to_silver(bronze):
    """
    Turn one bronze row into ("silver", record) or ("reject", reason).

    bronze is a dict with id, raw_line, raw_bytes, station, ingestion_mode.
    """
    text = line_text(bronze["raw_line"], bronze["raw_bytes"])
    if text is None:
        return "reject", "not_utf8_text"
    if not text.strip():
        return "reject", "blank_line"

    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return "reject", "invalid_json"
    if not isinstance(obj, dict):
        return "reject", "json_not_object"

    raw_dt = obj.get("dt")
    dt = parse_dt(raw_dt) if isinstance(raw_dt, str) else None
    if dt is None:
        return "reject", "missing_or_invalid_dt"

    node = obj.get("node") if isinstance(obj.get("node"), dict) else {}
    server = obj.get("server") if isinstance(obj.get("server"), dict) else {}

    station = bronze["station"]
    if not station or station == "unknown":
        station = node.get("hostname") if isinstance(node.get("hostname"), str) else None
    if not station:
        return "reject", "missing_station"

    flags = []
    record = {"station": station, "dt": dt}

    for column in FLOAT_COLUMNS:
        record[column] = to_number(obj.get(column), column, flags)
    for column in INT_COLUMNS:
        record[column] = to_number(obj.get(column), column, flags, integer=True)
    for column, key in NODE_INT_COLUMNS.items():
        record[column] = to_number(node.get(key), column, flags, integer=True)
    for column, key in NODE_TEXT_COLUMNS.items():
        record[column] = to_text(node.get(key))

    # The wind sensor reports -1 when the air is calm: there is no
    # direction to measure. Store that as "no direction", not as an angle.
    if record["dir_avg_deg"] == CALM_DIRECTION:
        record["dir_avg_deg"] = None
        flags.append("calm_no_direction")

    record["server_rmt_ip"] = to_text(server.get("rmt_ip"))
    raw_svr_dt = server.get("svr_dt")
    record["server_svr_dt"] = (
        parse_dt(raw_svr_dt) if isinstance(raw_svr_dt, str) else None
    )

    quality_flags(record, flags)

    record["bronze_id"] = bronze["id"]
    record["ingestion_mode"] = bronze["ingestion_mode"]
    record["quality_flags"] = flags
    return "silver", record


def transform_batch(bronze_rows):
    """
    Split a batch of bronze rows into silver records and rejects.

    Within the batch, a repeated (station, dt) keeps the later bronze row.
    """
    records = {}
    rejects = []
    for bronze in bronze_rows:
        kind, value = to_silver(bronze)
        if kind == "reject":
            rejects.append({"bronze_id": bronze["id"], "reason": value})
            continue
        key = (value["station"], value["dt"])
        current = records.get(key)
        if current is None or value["bronze_id"] > current["bronze_id"]:
            records[key] = value
    return list(records.values()), rejects


# ---------------------------------------------------------
# SQL
# ---------------------------------------------------------

UPDATE_COLUMNS = [c for c in SILVER_COLUMNS if c not in ("station", "dt")]

SILVER_UPSERT_SQL = (
    "INSERT INTO silver.weather ("
    + ", ".join(SILVER_COLUMNS)
    + ") VALUES ("
    + ", ".join(f"%({c})s" for c in SILVER_COLUMNS)
    + ") ON CONFLICT (station, dt) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in UPDATE_COLUMNS)
    + ", updated_at = now()"
    + " WHERE EXCLUDED.bronze_id > silver.weather.bronze_id;"
)

REJECT_INSERT_SQL = """
INSERT INTO silver.weather_rejects (bronze_id, reason)
VALUES (%(bronze_id)s, %(reason)s)
ON CONFLICT (bronze_id) DO NOTHING;
"""

READ_CHECKPOINT_SQL = """
SELECT last_bronze_id
FROM ops.transform_state
WHERE layer = 'silver'
FOR UPDATE;
"""

READ_BRONZE_SQL = """
SELECT id, raw_line, raw_bytes, station, ingestion_mode
FROM bronze.weather_raw
WHERE id > %s
ORDER BY id
LIMIT %s;
"""

WRITE_CHECKPOINT_SQL = """
UPDATE ops.transform_state
SET last_bronze_id = %s, updated_at = now()
WHERE layer = 'silver';
"""


# ---------------------------------------------------------
# One batch, one transaction
# ---------------------------------------------------------

def process_batch(conn, batch_size=None):
    """
    Process the next batch of bronze rows. Returns how many were read.

    Silver rows, rejects and the checkpoint commit together.
    """
    batch_size = batch_size or SILVER_BATCH_SIZE
    try:
        with conn.cursor() as cur:
            cur.execute(READ_CHECKPOINT_SQL)
            last_id = cur.fetchone()[0]

            cur.execute(READ_BRONZE_SQL, (last_id, batch_size))
            columns = [d[0] for d in cur.description]
            bronze_rows = [dict(zip(columns, row)) for row in cur.fetchall()]

            if not bronze_rows:
                conn.rollback()
                return 0

            records, rejects = transform_batch(bronze_rows)
            if records:
                cur.executemany(SILVER_UPSERT_SQL, records)
            if rejects:
                cur.executemany(REJECT_INSERT_SQL, rejects)
            cur.execute(WRITE_CHECKPOINT_SQL, (bronze_rows[-1]["id"],))

        conn.commit()
        return len(bronze_rows)

    except Exception:
        conn.rollback()
        raise


def catch_up(conn):
    """Process batches until silver has caught up with bronze."""
    total = 0
    while True:
        read = process_batch(conn)
        total += read
        if read:
            print(f"Silver processed {read} bronze line(s) ({total} this pass)")
            sys.stdout.flush()
        if read < SILVER_BATCH_SIZE:
            return total


def main():
    print(
        f"Silver transform every {SILVER_INTERVAL_SECONDS:g}s, "
        f"batches of {SILVER_BATCH_SIZE}"
    )
    while True:
        try:
            with psycopg.connect(**POSTGRES_V2_CONFIG) as conn:
                create_medallion_schema(conn)
                while True:
                    catch_up(conn)
                    time.sleep(SILVER_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            print("\nSilver transform stopped by user.")
            return
        except Exception as exc:
            print(f"Silver pass failed, will retry: {exc}")
            sys.stdout.flush()
            time.sleep(SILVER_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
