"""Send every station log line, unchanged, to the raw Kafka topic.

The message body is the line's exact bytes. Where the line came from
(station, file, line number, live or backfill) travels in Kafka headers,
so the line itself is never modified.

Two modes, one script:

    python -m weather_platform.medallion.raw_producer            # live
    python -m weather_platform.medallion.raw_producer --backfill # once

Live mode polls every PRODUCER_POLL_SECONDS and sends lines past its
checkpoint (ops.source_checkpoint). Backfill mode sends every line of
every file once, then exits; it does not touch the checkpoint.

Lines may be sent more than once (a rerun, or a crash between the Kafka
flush and the checkpoint update). That is safe: bronze stores each
(station, file, line number) only once.
"""
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urljoin

import psycopg
import requests
from confluent_kafka import KafkaException, Producer

from weather_platform.config import (
    KAFKA_BOOTSTRAP_SERVERS,
    MEDALLION_BACKFILL_FILE_PAUSE_SECONDS,
    MEDALLION_RAW_TOPIC,
    POSTGRES_V2_CONFIG,
    PRODUCER_POLL_SECONDS,
    STATION_URLS,
)
from weather_platform.medallion.schema import create_medallion_schema
from weather_platform.producer import list_server_files


# ---------------------------------------------------------
# Splitting a file into exact lines
# ---------------------------------------------------------

def split_lines(content, hold_partial_tail):
    """
    Split file bytes into lines without decoding or changing them.

    Lines end at b"\\n"; the newline itself is not part of the line, but
    anything else (including a trailing b"\\r") is kept. Blank lines are
    kept, because they are part of the file.

    If the file does not end with a newline, its last line may still be
    being written. hold_partial_tail=True leaves that line out, so it is
    sent on a later poll once it is complete. Use it for each station's
    newest file; older files are finished, so their last line is kept.
    """
    if not content:
        return []

    pieces = content.split(b"\n")

    if content.endswith(b"\n"):
        pieces.pop()
    elif hold_partial_tail:
        pieces.pop()

    return pieces


# ---------------------------------------------------------
# Kafka message
# ---------------------------------------------------------

def message_for(station, source_file, line_number, line, mode, published_at):
    """Build the Kafka key, value and headers for one line."""
    key = f"{station}|{source_file}|{line_number}"
    headers = [
        ("station", station.encode("utf-8")),
        ("source_file", source_file.encode("utf-8")),
        ("line_number", str(line_number).encode("utf-8")),
        ("ingestion_mode", mode.encode("utf-8")),
        ("published_at", published_at.encode("utf-8")),
    ]
    return key.encode("utf-8"), line, headers


def publish_lines(producer, station, source_file, lines, first_line_number, mode):
    """
    Send lines to Kafka and wait until every one is acknowledged.

    first_line_number is the 1-based number of lines[0] in the file.
    Raises if any message fails, so callers never advance a checkpoint
    past lines that did not reach Kafka.
    """
    if not lines:
        return 0

    failures = []
    published_at = datetime.now(timezone.utc).isoformat()

    def on_delivery(error, message):
        if error is not None:
            failures.append(str(error))

    for index, line in enumerate(lines):
        key, value, headers = message_for(
            station,
            source_file,
            first_line_number + index,
            line,
            mode,
            published_at,
        )
        while True:
            try:
                producer.produce(
                    topic=MEDALLION_RAW_TOPIC,
                    key=key,
                    value=value,
                    headers=headers,
                    on_delivery=on_delivery,
                )
                break
            except BufferError:
                producer.poll(1.0)
        producer.poll(0)

    remaining = producer.flush(timeout=120)
    if remaining:
        raise KafkaException(f"{remaining} messages were not delivered")
    if failures:
        raise KafkaException(
            f"{len(failures)} messages failed: {failures[0]}"
        )

    return len(lines)


def fetch_file(url, filename):
    response = requests.get(urljoin(url, filename), timeout=120)
    response.raise_for_status()
    return response.content


# ---------------------------------------------------------
# Checkpoint (live mode only)
# ---------------------------------------------------------

def load_checkpoint(conn, station):
    row = conn.execute(
        """
        SELECT source_file, lines_published
        FROM ops.source_checkpoint
        WHERE station = %s;
        """,
        (station,),
    ).fetchone()
    return (row[0], row[1]) if row else None


def save_checkpoint(conn, station, source_file, lines_published):
    conn.execute(
        """
        INSERT INTO ops.source_checkpoint
            (station, source_file, lines_published, updated_at)
        VALUES (%s, %s, %s, now())
        ON CONFLICT (station) DO UPDATE SET
            source_file = EXCLUDED.source_file,
            lines_published = EXCLUDED.lines_published,
            updated_at = now();
        """,
        (station, source_file, lines_published),
    )
    conn.commit()


def files_to_read(files, checkpoint):
    """
    Choose which files a live poll reads, and where to start in each.

    Returns a list of (filename, already_sent_line_count). With no
    checkpoint yet, live mode starts at the newest file; the backfill
    covers everything older.
    """
    if not files:
        return []

    if checkpoint is None:
        return [(files[-1], 0)]

    checkpoint_file, sent = checkpoint
    plan = []
    for filename in files:
        if filename < checkpoint_file:
            continue
        plan.append((filename, sent if filename == checkpoint_file else 0))
    return plan


# ---------------------------------------------------------
# Live mode
# ---------------------------------------------------------

def poll_station(conn, producer, station, url):
    files = list_server_files(url)
    plan = files_to_read(files, load_checkpoint(conn, station))
    newest = files[-1] if files else None
    total = 0

    for filename, already_sent in plan:
        lines = split_lines(
            fetch_file(url, filename),
            hold_partial_tail=(filename == newest),
        )
        new_lines = lines[already_sent:]
        total += publish_lines(
            producer,
            station,
            filename,
            new_lines,
            first_line_number=already_sent + 1,
            mode="live",
        )
        # Only after Kafka has every line does the checkpoint move.
        save_checkpoint(conn, station, filename, max(len(lines), already_sent))

    return total


def run_live(producer):
    while True:
        try:
            with psycopg.connect(**POSTGRES_V2_CONFIG) as conn:
                create_medallion_schema(conn)
                for station, url in STATION_URLS.items():
                    try:
                        sent = poll_station(conn, producer, station, url)
                        print(f"[{station}] sent {sent} new line(s)")
                    except Exception as exc:
                        conn.rollback()
                        print(f"[{station}] poll failed, will retry: {exc}")
        except Exception as exc:
            print(f"Raw producer cycle failed, will retry: {exc}")

        sys.stdout.flush()
        time.sleep(PRODUCER_POLL_SECONDS)


# ---------------------------------------------------------
# Backfill mode
# ---------------------------------------------------------

def run_backfill(producer):
    for station, url in STATION_URLS.items():
        files = list_server_files(url)
        newest = files[-1] if files else None
        print(f"[{station}] backfilling {len(files)} file(s)")
        total = 0
        for filename in files:
            lines = split_lines(
                fetch_file(url, filename),
                hold_partial_tail=(filename == newest),
            )
            total += publish_lines(
                producer,
                station,
                filename,
                lines,
                first_line_number=1,
                mode="backfill",
            )
            print(f"[{station}] {filename}: {len(lines)} line(s)")
            time.sleep(MEDALLION_BACKFILL_FILE_PAUSE_SECONDS)
        print(f"[{station}] backfill sent {total} line(s)")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    producer = Producer({
        "bootstrap.servers": KAFKA_BOOTSTRAP_SERVERS,
        "client.id": "weather-raw-producer-v2",
        "enable.idempotence": True,
    })
    print(f"Raw producer sending to topic: {MEDALLION_RAW_TOPIC}")

    if "--backfill" in argv:
        run_backfill(producer)
    else:
        run_live(producer)


if __name__ == "__main__":
    main()
