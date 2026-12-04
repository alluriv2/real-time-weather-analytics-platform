import unittest
from unittest.mock import MagicMock, patch

from confluent_kafka import KafkaException

from weather_platform.medallion import raw_producer
from weather_platform.medallion.raw_producer import (
    files_to_read,
    message_for,
    publish_lines,
    split_lines,
)


class SplitLinesTests(unittest.TestCase):
    def test_lines_are_exact_bytes(self):
        content = b'{"a": 1}\n  {"b":2}  \n'
        self.assertEqual(
            split_lines(content, hold_partial_tail=True),
            [b'{"a": 1}', b'  {"b":2}  '],
        )

    def test_windows_line_endings_are_kept(self):
        self.assertEqual(
            split_lines(b"one\r\ntwo\r\n", hold_partial_tail=True),
            [b"one\r", b"two\r"],
        )

    def test_blank_lines_are_kept(self):
        self.assertEqual(
            split_lines(b"one\n\ntwo\n", hold_partial_tail=True),
            [b"one", b"", b"two"],
        )

    def test_half_written_last_line_is_held_in_newest_file(self):
        self.assertEqual(
            split_lines(b'one\n{"dt":"2026-', hold_partial_tail=True),
            [b"one"],
        )

    def test_last_line_without_newline_is_kept_in_finished_file(self):
        self.assertEqual(
            split_lines(b"one\ntwo", hold_partial_tail=False),
            [b"one", b"two"],
        )

    def test_empty_file(self):
        self.assertEqual(split_lines(b"", hold_partial_tail=True), [])


class FilesToReadTests(unittest.TestCase):
    FILES = ["20261201.txt", "20261202.txt", "20261203.txt"]

    def test_no_checkpoint_starts_at_newest_file(self):
        self.assertEqual(files_to_read(self.FILES, None), [("20261203.txt", 0)])

    def test_resumes_inside_checkpoint_file(self):
        self.assertEqual(
            files_to_read(self.FILES, ("20261203.txt", 500)),
            [("20261203.txt", 500)],
        )

    def test_catches_up_across_new_files(self):
        self.assertEqual(
            files_to_read(self.FILES, ("20261202.txt", 1200)),
            [("20261202.txt", 1200), ("20261203.txt", 0)],
        )

    def test_no_files(self):
        self.assertEqual(files_to_read([], None), [])


class MessageTests(unittest.TestCase):
    def test_body_is_the_line_and_source_is_in_headers(self):
        line = b'{"dt":"x"}'
        key, value, headers = message_for(
            "wx_waverly", "20261203.txt", 7, line, "backfill", "t"
        )
        self.assertIs(value, line)
        self.assertEqual(key, b"wx_waverly|20261203.txt|7")
        self.assertEqual(
            dict(headers),
            {
                "station": b"wx_waverly",
                "source_file": b"20261203.txt",
                "line_number": b"7",
                "ingestion_mode": b"backfill",
                "published_at": b"t",
            },
        )


class PublishLinesTests(unittest.TestCase):
    def test_numbers_lines_from_given_start_and_flushes(self):
        producer = MagicMock()
        producer.flush.return_value = 0
        sent = publish_lines(producer, "s", "f.txt", [b"a", b"b"], 41, "live")
        self.assertEqual(sent, 2)
        numbers = [
            dict(call.kwargs["headers"])["line_number"]
            for call in producer.produce.call_args_list
        ]
        self.assertEqual(numbers, [b"41", b"42"])
        producer.flush.assert_called_once()

    def test_undelivered_messages_raise(self):
        producer = MagicMock()
        producer.flush.return_value = 3
        with self.assertRaises(KafkaException):
            publish_lines(producer, "s", "f.txt", [b"a"], 1, "live")

    def test_nothing_to_send(self):
        producer = MagicMock()
        self.assertEqual(publish_lines(producer, "s", "f", [], 1, "live"), 0)
        producer.produce.assert_not_called()


class PollStationTests(unittest.TestCase):
    def test_checkpoint_moves_only_after_publishing(self):
        conn = MagicMock()
        producer = MagicMock()
        order = []
        with patch.object(raw_producer, "list_server_files",
                          return_value=["20261203.txt"]), \
             patch.object(raw_producer, "load_checkpoint",
                          return_value=("20261203.txt", 1)), \
             patch.object(raw_producer, "fetch_file",
                          return_value=b"a\nb\nc\npartial"), \
             patch.object(raw_producer, "publish_lines",
                          side_effect=lambda *a, **k: order.append(("publish", a[3], k)) or len(a[3])), \
             patch.object(raw_producer, "save_checkpoint",
                          side_effect=lambda *a: order.append(("save", a[2], a[3]))):
            sent = raw_producer.poll_station(conn, producer, "s", "http://x/")
        self.assertEqual(sent, 2)
        self.assertEqual(order[0][0], "publish")
        self.assertEqual(order[0][1], [b"b", b"c"])
        self.assertEqual(order[0][2]["first_line_number"], 2)
        self.assertEqual(order[1], ("save", "20261203.txt", 3))


if __name__ == "__main__":
    unittest.main()
