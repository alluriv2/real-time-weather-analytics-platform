"""Land every Kafka message, unchanged, in bronze.weather_raw.

This consumer only writes bronze. Cleaning and shaping happen later in
the transform job (bronze -> silver -> gold), so nothing is ever dropped
here: messages that are not valid JSON are kept as text.

It reads the live topic and the backfill topic under its own consumer
group, so the live consumer and database are unaffected.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

import psycopg
from confluent_kafka import Consumer, KafkaError, KafkaException

from weather_platform.config import (
    CONSUMER_BATCH_SIZE,
    CONSUMER_BATCH_TIMEOUT_SECONDS,
    CONSUMER_STALL_TIMEOUT_SECONDS,
    KAFKA_BOOTSTRAP_SERVERS,
    MEDALLION_BACKFILL_TOPIC,
    MEDALLION_CONSUMER_GROUP,
    MEDALLION_KAFKA_TOPICS,
    POSTGRES_V2_CONFIG,
)
from weather_platform.consumer import StallWatchdog, kafka_offsets_after
from weather_platform.medallion.schema import create_medallion_schema


BRONZE_INSERT_SQL = """
INSERT INTO bronze.weather_raw (
    kafka_topic,
    kafka_partition,
    kafka_offset,
    kafka_key,
    kafka_timestamp,
    payload,
    payload_text,
    ingestion_mode
)
VALUES (
    %(kafka_topic)s,
    %(kafka_partition)s,
    %(kafka_offset)s,
    %(kafka_key)s,
    %(kafka_timestamp)s,
    %(payload)s,
    %(payload_text)s,
    %(ingestion_mode)s
)
ON CONFLICT (kafka_topic, kafka_partition, kafka_offset) DO NOTHING;
"""


# ---------------------------------------------------------
# Message -> bronze row
# ---------------------------------------------------------

def decode_text(raw):
    """Decode bytes as UTF-8 without ever failing."""
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8", errors="replace")


def parse_payload(raw_value):
    """
    Return (payload_json, payload_text).

    payload_json is the original JSON text when it is a valid JSON
    object that PostgreSQL's JSONB can store; otherwise payload_text
    holds the message exactly as received (decoded as UTF-8).
    """
    text = decode_text(raw_value)

    if text is None:
        return None, ""

    try:
        if isinstance(raw_value, bytes):
            raw_value.decode("utf-8")
        parsed = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, text

    # JSONB cannot store the NUL character, so keep such messages as text.
    if not isinstance(parsed, dict) or "\\u0000" in text or "\x00" in text:
        return None, text

    return text, None


def ingestion_mode_for(topic, payload_text_or_json, backfill_topic):
    if topic == backfill_topic:
        return "backfill"
    if payload_text_or_json:
        try:
            mode = json.loads(payload_text_or_json).get("ingestion_mode")
        except (json.JSONDecodeError, AttributeError):
            mode = None
        if mode:
            return str(mode)
    return "live"


def kafka_timestamp(msg):
    try:
        timestamp_type, value = msg.timestamp()
    except (TypeError, ValueError):
        return None
    if not value or value < 0:
        return None
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc)


def bronze_row(msg, backfill_topic=MEDALLION_BACKFILL_TOPIC):
    payload, payload_text = parse_payload(msg.value())
    return {
        "kafka_topic": msg.topic(),
        "kafka_partition": msg.partition(),
        "kafka_offset": msg.offset(),
        "kafka_key": decode_text(msg.key()),
        "kafka_timestamp": kafka_timestamp(msg),
        "payload": payload,
        "payload_text": payload_text,
        "ingestion_mode": ingestion_mode_for(
            msg.topic(),
            payload,
            backfill_topic,
        ),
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

    Returns (data_messages, waiting) where waiting is True when a topic
    does not exist yet (the backfill topic before its first run).
    Any other Kafka error is raised.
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
    consumer.subscribe(MEDALLION_KAFKA_TOPICS)

    print(f"Bronze consumer reading: {', '.join(MEDALLION_KAFKA_TOPICS)}")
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
                            "A subscribed topic does not exist yet "
                            "(normal before the first backfill); "
                            "continuing with the others."
                        )
                        warned_waiting = True

                    if not data:
                        continue

                    rows = [bronze_row(msg) for msg in data]
                    write_bronze_batch(conn, rows)

                    # Commit Kafka offsets only after PostgreSQL commits.
                    # A crash in between replays the batch, and the
                    # ON CONFLICT clause makes that replay harmless.
                    consumer.commit(
                        offsets=kafka_offsets_after(data),
                        asynchronous=False,
                    )

                    non_json = sum(1 for row in rows if row["payload"] is None)
                    print(
                        f"Landed {len(rows)} messages in bronze"
                        + (f" ({non_json} kept as text)" if non_json else "")
                    )

                except Exception as exc:
                    print(f"Error landing batch in bronze: {exc}")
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
