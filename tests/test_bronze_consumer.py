import json
import unittest
from unittest.mock import MagicMock

from confluent_kafka import KafkaError, KafkaException

from weather_platform.medallion.bronze_consumer import (
    bronze_row,
    ingestion_mode_for,
    parse_payload,
    split_batch,
    write_bronze_batch,
)


class FakeError:
    def __init__(self, code):
        self._code = code

    def code(self):
        return self._code


class FakeMessage:
    def __init__(
        self,
        value=b"{}",
        topic="live",
        partition=0,
        offset=0,
        key=b"wx_waverly|2026-01-01T00:00:00",
        timestamp=(1, 1767225600000),
        error=None,
    ):
        self._value = value
        self._topic = topic
        self._partition = partition
        self._offset = offset
        self._key = key
        self._timestamp = timestamp
        self._error = error

    def value(self):
        return self._value

    def topic(self):
        return self._topic

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset

    def key(self):
        return self._key

    def timestamp(self):
        return self._timestamp

    def error(self):
        return self._error


class ParsePayloadTests(unittest.TestCase):
    def test_valid_json_object_goes_to_payload(self):
        raw = json.dumps({"station": "wx_waverly", "dt": "x"}).encode()
        payload, text = parse_payload(raw)
        self.assertEqual(json.loads(payload)["station"], "wx_waverly")
        self.assertIsNone(text)

    def test_broken_json_is_kept_as_text(self):
        payload, text = parse_payload(b'{"station": ')
        self.assertIsNone(payload)
        self.assertEqual(text, '{"station": ')

    def test_json_that_is_not_an_object_is_kept_as_text(self):
        payload, text = parse_payload(b"[1, 2]")
        self.assertIsNone(payload)
        self.assertEqual(text, "[1, 2]")

    def test_nul_character_is_kept_as_text(self):
        raw = b'{"hostname": "a\\u0000b"}'
        payload, text = parse_payload(raw)
        self.assertIsNone(payload)
        self.assertEqual(text, raw.decode())

    def test_invalid_utf8_is_kept_as_text(self):
        payload, text = parse_payload(b'{"a": "\xff"}')
        self.assertIsNone(payload)
        self.assertIsNotNone(text)

    def test_empty_message_is_kept_as_empty_text(self):
        payload, text = parse_payload(None)
        self.assertIsNone(payload)
        self.assertEqual(text, "")


class IngestionModeTests(unittest.TestCase):
    def test_backfill_topic_is_backfill(self):
        self.assertEqual(
            ingestion_mode_for("bf", '{"ingestion_mode": "live"}', "bf"),
            "backfill",
        )

    def test_payload_tag_is_used_on_live_topic(self):
        self.assertEqual(
            ingestion_mode_for("live", '{"ingestion_mode": "backfill"}', "bf"),
            "backfill",
        )

    def test_untagged_live_message_is_live(self):
        self.assertEqual(ingestion_mode_for("live", "{}", "bf"), "live")
        self.assertEqual(ingestion_mode_for("live", None, "bf"), "live")


class BronzeRowTests(unittest.TestCase):
    def test_row_keeps_kafka_position_and_key(self):
        row = bronze_row(
            FakeMessage(topic="live", partition=2, offset=41),
            backfill_topic="bf",
        )
        self.assertEqual(row["kafka_topic"], "live")
        self.assertEqual(row["kafka_partition"], 2)
        self.assertEqual(row["kafka_offset"], 41)
        self.assertEqual(row["kafka_key"], "wx_waverly|2026-01-01T00:00:00")
        self.assertEqual(row["kafka_timestamp"].year, 2026)
        self.assertEqual(row["ingestion_mode"], "live")

    def test_missing_key_and_timestamp_are_allowed(self):
        row = bronze_row(
            FakeMessage(key=None, timestamp=(0, -1)),
            backfill_topic="bf",
        )
        self.assertIsNone(row["kafka_key"])
        self.assertIsNone(row["kafka_timestamp"])


class SplitBatchTests(unittest.TestCase):
    def test_unknown_topic_means_waiting_not_failure(self):
        good = FakeMessage()
        missing = FakeMessage(error=FakeError(KafkaError.UNKNOWN_TOPIC_OR_PART))
        data, waiting = split_batch([good, missing])
        self.assertEqual(data, [good])
        self.assertTrue(waiting)

    def test_other_kafka_errors_raise(self):
        bad = FakeMessage(error=FakeError(KafkaError._TRANSPORT))
        with self.assertRaises(KafkaException):
            split_batch([bad])


class WriteBronzeBatchTests(unittest.TestCase):
    def test_batch_commits_once(self):
        conn = MagicMock()
        rows = [{"a": 1}, {"a": 2}]
        write_bronze_batch(conn, rows)
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.executemany.assert_called_once()
        self.assertEqual(cursor.executemany.call_args[0][1], rows)
        conn.commit.assert_called_once()

    def test_batch_rolls_back_on_error(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.executemany.side_effect = RuntimeError("db down")
        with self.assertRaises(RuntimeError):
            write_bronze_batch(conn, [{"a": 1}])
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_empty_batch_does_nothing(self):
        conn = MagicMock()
        write_bronze_batch(conn, [])
        conn.cursor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
