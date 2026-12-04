import unittest
from unittest.mock import MagicMock

from confluent_kafka import KafkaError, KafkaException

from weather_platform.medallion.bronze_consumer import (
    bronze_row,
    raw_content,
    split_batch,
    write_bronze_batch,
)

LINE = b'{"dt":"2026-12-03T23:40:00-0500","temps_avg_f":41.2}'

HEADERS = [
    ("station", b"wx_waverly"),
    ("source_file", b"20261203.txt"),
    ("line_number", b"1421"),
    ("ingestion_mode", b"live"),
    ("published_at", b"2026-12-04T04:41:05+00:00"),
]


class FakeError:
    def __init__(self, code):
        self._code = code

    def code(self):
        return self._code


class FakeMessage:
    def __init__(self, value=LINE, headers=HEADERS, topic="weather-raw-v2",
                 partition=0, offset=7, error=None):
        self._value = value
        self._headers = headers
        self._topic = topic
        self._partition = partition
        self._offset = offset
        self._error = error

    def value(self):
        return self._value

    def headers(self):
        return self._headers

    def topic(self):
        return self._topic

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset

    def error(self):
        return self._error


class RawContentTests(unittest.TestCase):
    def test_line_is_stored_exactly(self):
        line = b'  {"a": 1,   "b":"x"}\r'
        raw_line, raw_bytes = raw_content(line)
        self.assertEqual(raw_line.encode("utf-8"), line)
        self.assertIsNone(raw_bytes)

    def test_broken_json_is_stored_unchanged(self):
        raw_line, raw_bytes = raw_content(b'{"station": ')
        self.assertEqual(raw_line, '{"station": ')
        self.assertIsNone(raw_bytes)

    def test_blank_line_is_kept(self):
        self.assertEqual(raw_content(b""), ("", None))

    def test_nul_byte_goes_to_raw_bytes(self):
        line = b'{"h":"a\x00b"}'
        raw_line, raw_bytes = raw_content(line)
        self.assertIsNone(raw_line)
        self.assertEqual(raw_bytes, line)

    def test_invalid_utf8_goes_to_raw_bytes(self):
        line = b'{"a":"\xff"}'
        raw_line, raw_bytes = raw_content(line)
        self.assertIsNone(raw_line)
        self.assertEqual(raw_bytes, line)


class BronzeRowTests(unittest.TestCase):
    def test_row_takes_source_from_headers(self):
        row = bronze_row(FakeMessage())
        self.assertEqual(row["raw_line"].encode("utf-8"), LINE)
        self.assertEqual(row["station"], "wx_waverly")
        self.assertEqual(row["source_file"], "20261203.txt")
        self.assertEqual(row["line_number"], 1421)
        self.assertEqual(row["ingestion_mode"], "live")
        self.assertEqual(row["published_at"].year, 2026)
        self.assertEqual(row["kafka_offset"], 7)

    def test_message_without_headers_is_kept_by_kafka_position(self):
        row = bronze_row(FakeMessage(headers=None, partition=2, offset=99))
        self.assertEqual(row["station"], "unknown")
        self.assertEqual(row["source_file"], "kafka:weather-raw-v2:2")
        self.assertEqual(row["line_number"], 99)
        self.assertEqual(row["ingestion_mode"], "unknown")
        self.assertEqual(row["raw_line"].encode("utf-8"), LINE)


class SplitBatchTests(unittest.TestCase):
    def test_unknown_topic_means_waiting_not_failure(self):
        good = FakeMessage()
        missing = FakeMessage(error=FakeError(KafkaError.UNKNOWN_TOPIC_OR_PART))
        data, waiting = split_batch([good, missing])
        self.assertEqual(data, [good])
        self.assertTrue(waiting)

    def test_other_kafka_errors_raise(self):
        with self.assertRaises(KafkaException):
            split_batch([FakeMessage(error=FakeError(KafkaError._TRANSPORT))])


class WriteBronzeBatchTests(unittest.TestCase):
    def test_batch_commits_once(self):
        conn = MagicMock()
        rows = [{"a": 1}, {"a": 2}]
        write_bronze_batch(conn, rows)
        cursor = conn.cursor.return_value.__enter__.return_value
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
