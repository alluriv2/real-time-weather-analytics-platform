"""Store every raw station line from Kafka in bronze.weather_raw, unchanged.

The message body is the exact line from the station's log file; the
headers say where it came from. Nothing is parsed or cleaned here: that
is the silver layer's job.

Reads only the raw topic, under its own consumer group, so the live
consumer and database are unaffected.
"""
import os
import sys
import time
from datetime import datetime

import psycopg
from confluent_kafka import Consumer, KafkaError, KafkaException

from weather_platform.config import (
    CONSUMER_BATCH_SIZE,
    CONSUMER_BATCH_TIMEOUT_SECONDS,
    CONSUMER_STALL_TIMEOUT_SECONDS,
    KAFKA_BOOTSTRAP_SERVERS,
    MEDALLION_CONSUMER_GROUP,
    MEDALLION_RAW_TOPIC,
    POSTGRES_V2_CONFIG,
)
from weather_platform.consumer import StallWatchdog, kafka_offsets_after
from weather_platform.medallion.schema import create_medallion_schema


BRONZE_INSERT_SQL = """
INSERT INTO bronze.weather_raw (
    raw_line,
    raw_bytes,
    station,
    source_file,
    line_number,
    ingestion_mode,
    published_at,
    kafka_topic,
    kafka_partition,
    kafka_offset
)
VALUES (
    %(raw_line)s,
    %(raw_bytes)s,
    %(station)s,
    %(source_file)s,
    %(line_number)s,
    %(ingestion_mode)s,
    %(published_at)s,
    %(kafka_topic)s,
    %(kafka_partition)s,
    %(kafka_offset)s
)
ON CONFLICT (station, source_file, line_number) DO NOTHING;
"""


# ---------------------------------------------------------
# Message -> bronze row
# ---------------------------------------------------------

def raw_content(value):
    """
    Return (raw_line, raw_bytes) for a message body, unchanged.

    The line is stored as text when it is valid UTF-8 without NUL bytes
    (always the case for normal station lines); otherwise the exact bytes
    are stored instead, since a TEXT column cannot hold them.
    """
    if value is None:
        value = b""
    if b"\x00" not in value:
        try:
            return value.decode("utf-8"), None
        except UnicodeDecodeError:
            pass
    return None, bytes(value)


def header_map(msg):
    headers = {}
    for key, value in msg.headers() or []:
        if value is not None:
            headers[key] = value.decode("utf-8", errors="replace")
    return headers


def parse_timestamp(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def bronze_row(msg):
    raw_line, raw_bytes = raw_content(msg.value())
    headers = header_map(msg)

    try:
        line_number = int(headers["line_number"])
        station = headers["station"]
        source_file = headers["source_file"]
    except (KeyError, ValueError):
        # Not from the raw producer. Keep it anyway, identified by its
        # Kafka position, so nothing is lost and nothing blocks.
        station = headers.get("station") or "unknown"
        source_file = f"kafka:{msg.topic()}:{msg.partition()}"
        line_number = msg.offset()

    return {
        "raw_line": raw_line,
        "raw_bytes": raw_bytes,
        "station": station,
        "source_file": source_file,
        "line_number": line_number,
        "ingestion_mode": headers.get("ingestion_mode") or "unknown",
        "published_at": parse_timestamp(headers.get("published_at")),
        "kafka_topic": msg.topic(),
        "kafka_partition": msg.partition(),
        "kafka_offset": msg.offset(),
    }


# ---------------------------------------------------------
# Database write
# ---------------------------------------------------------

def write_bronze_batch(conn, rows):
    """Insert a batch of bronze rows in one transaction."""
    if not rows:
        return
    try:
        with conn.cursor() as cur:
            cur.executemany(BRONZE_INSERT_SQL, rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def split_batch(messages):
    """
    Separate data messages from Kafka error events.

    Returns (data_messages, waiting); waiting is True when the topic does
    not exist yet (before the raw producer's first message). Any other
    Kafka error is raised.
    """
    data = []
    waiting = False
    for msg in messages:
        error = msg.error()
        if error is None:
            data.append(msg)
        elif error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
            waiting = True
        elif error.code() == KafkaError._PARTITION_EOF:
            continue
        else:
            raise KafkaException(error)
    return data, waiting


# ---------------------------------------------------------
# Main loop
# ---------------------------------------------------------

def main():
    consumer = Consumer({
        "bootstrap.servers": KAFKA_BOOTSTRAP_SERVERS,
        "group.id": MEDALLION_CONSUMER_GROUP,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
    })
    consumer.subscribe([MEDALLION_RAW_TOPIC])

    print(f"Bronze consumer reading: {MEDALLION_RAW_TOPIC}")
    print(f"Consumer group: {MEDALLION_CONSUMER_GROUP}")

    warned_waiting = False

    try:
        with psycopg.connect(**POSTGRES_V2_CONFIG) as conn:
            create_medallion_schema(conn)

            watchdog = StallWatchdog(
                CONSUMER_STALL_TIMEOUT_SECONDS,
                time.monotonic(),
            )

            while True:
                messages = consumer.consume(
                    num_messages=CONSUMER_BATCH_SIZE,
                    timeout=CONSUMER_BATCH_TIMEOUT_SECONDS,
                )

                if watchdog.is_stalled(
                    bool(consumer.assignment()),
                    time.monotonic(),
                ):
                    print(
                        "Bronze consumer has held no partition assignment "
                        f"for over {CONSUMER_STALL_TIMEOUT_SECONDS:g} "
                        "seconds; exiting so Docker restarts it."
                    )
                    sys.stdout.flush()
                    os._exit(1)

                if not messages:
                    continue

                try:
                    data, waiting = split_batch(messages)

                    if waiting and not warned_waiting:
                        print(
                            "The raw topic does not exist yet; waiting "
                            "for the raw producer's first message."
                        )
                        warned_waiting = True

                    if not data:
                        continue

                    rows = [bronze_row(msg) for msg in data]
                    write_bronze_batch(conn, rows)

                    # Commit Kafka offsets only after PostgreSQL commits.
                    # A crash in between replays the batch; the unique
                    # (station, source_file, line_number) makes that safe.
                    consumer.commit(
                        offsets=kafka_offsets_after(data),
                        asynchronous=False,
                    )
                    print(f"Stored {len(rows)} raw line(s) in bronze")

                except Exception as exc:
                    print(f"Error storing batch in bronze: {exc}")
                    print(
                        "Stopping; uncommitted Kafka offsets will be "
                        "replayed safely on restart."
                    )
                    break

    except KeyboardInterrupt:
        print("\nBronze consumer stopped by user.")

    finally:
        consumer.close()


if __name__ == "__main__":
    main()
