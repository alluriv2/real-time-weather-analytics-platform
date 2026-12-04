import json
import unittest
from datetime import datetime
from unittest.mock import MagicMock

from weather_platform.medallion.silver import (
    SILVER_COLUMNS,
    SILVER_UPSERT_SQL,
    process_batch,
    to_silver,
    transform_batch,
)

LINE = {
    "node": {
        "uptime_seconds": 1719491,
        "millis": 1719491395,
        "ip": "192.168.1.159",
        "wifi_ssid": "mrwifi",
        "hostname": "wx_waverly",
    },
    "dt": "2025-12-01T00:04:00-0500",
    "vel_avg_mph": 4.3, "vel_min_mph": 2.5, "vel_max_mph": 7,
    "dir_avg_deg": 191,
    "temps_avg_f": 32.9, "temps_min_f": 32.9, "temps_max_f": 32.9,
    "tempb_avg_f": 35.8, "tempb_min_f": 35.8, "tempb_max_f": 35.8,
    "hum_avg_pct": 88.2, "hum_min_pct": 88.1, "hum_max_pct": 88.2,
    "pres_avg_pa": 99921, "pres_min_pa": 99919, "pres_max_pa": 99922,
    "lux_avg_lx": 0, "lux_min_lx": 0, "lux_max_lx": 0,
    "rain_inc_count": 0, "rain_inc_in": 0,
    "server": {"rmt_ip": "209.23.95.87", "svr_dt": "2025-11-30T21:05:10-08:00"},
}


def bronze(id_=1, line=None, raw_line=None, raw_bytes=None,
           station="wx_waverly", mode="backfill", **changes):
    if raw_line is None and raw_bytes is None:
        obj = dict(LINE if line is None else line)
        obj.update(changes)
        raw_line = json.dumps(obj)
    return {
        "id": id_,
        "raw_line": raw_line,
        "raw_bytes": raw_bytes,
        "station": station,
        "ingestion_mode": mode,
    }


class ToSilverTests(unittest.TestCase):
    def test_real_station_line_becomes_a_clean_record(self):
        kind, record = to_silver(bronze())
        self.assertEqual(kind, "silver")
        self.assertEqual(record["station"], "wx_waverly")
        self.assertEqual(record["dt"], datetime(2025, 12, 1, 0, 4))
        self.assertEqual(record["temps_avg_f"], 32.9)
        self.assertEqual(record["pres_avg_pa"], 99921)
        self.assertEqual(record["vel_max_mph"], 7.0)
        self.assertEqual(record["node_ip"], "192.168.1.159")
        self.assertEqual(record["server_svr_dt"], datetime(2025, 11, 30, 21, 5, 10))
        self.assertEqual(record["quality_flags"], [])
        self.assertEqual(record["bronze_id"], 1)
        self.assertEqual(record["ingestion_mode"], "backfill")

    def test_record_has_every_silver_column(self):
        _, record = to_silver(bronze())
        self.assertEqual(set(record), set(SILVER_COLUMNS))

    def test_rejects_with_reasons(self):
        cases = {
            "blank_line": bronze(raw_line="   "),
            "invalid_json": bronze(raw_line='{"dt": '),
            "json_not_object": bronze(raw_line="[1, 2]"),
            "missing_or_invalid_dt": bronze(dt="not a date"),
            "not_utf8_text": bronze(raw_bytes=b'{"a":"\xff"}'),
        }
        for reason, row in cases.items():
            self.assertEqual(to_silver(row), ("reject", reason), reason)

    def test_missing_dt_is_rejected(self):
        line = dict(LINE)
        del line["dt"]
        self.assertEqual(
            to_silver(bronze(line=line)),
            ("reject", "missing_or_invalid_dt"),
        )

    def test_unknown_station_falls_back_to_hostname(self):
        _, record = to_silver(bronze(station="unknown"))
        self.assertEqual(record["station"], "wx_waverly")

    def test_no_station_at_all_is_rejected(self):
        line = dict(LINE, node={})
        self.assertEqual(
            to_silver(bronze(line=line, station="unknown")),
            ("reject", "missing_station"),
        )

    def test_nul_bytes_line_is_still_parsed(self):
        raw = json.dumps(LINE).replace('"mrwifi"', '"mr\\u0000wifi"').encode()
        raw = raw.replace(b"\\u0000", b"\x00")
        kind, record = to_silver(bronze(raw_bytes=raw))
        self.assertEqual(kind, "silver")
        self.assertEqual(record["wifi_ssid"], "mrwifi")

    def test_non_numeric_value_is_emptied_and_flagged(self):
        _, record = to_silver(bronze(temps_avg_f="hot", hum_avg_pct=True))
        self.assertIsNone(record["temps_avg_f"])
        self.assertIsNone(record["hum_avg_pct"])
        self.assertIn("not_numeric:temps_avg_f", record["quality_flags"])
        self.assertIn("not_numeric:hum_avg_pct", record["quality_flags"])

    def test_numeric_string_is_converted(self):
        _, record = to_silver(bronze(temps_avg_f="41.5"))
        self.assertEqual(record["temps_avg_f"], 41.5)
        self.assertEqual(record["quality_flags"], [])

    def test_out_of_range_readings_are_kept_and_flagged(self):
        kind, record = to_silver(bronze(
            hum_max_pct=104.0, pres_avg_pa=50000, temps_avg_f=-80,
            dir_avg_deg=400, rain_inc_in=-1,
        ))
        self.assertEqual(kind, "silver")
        self.assertEqual(record["hum_max_pct"], 104.0)
        for column in ("hum_max_pct", "pres_avg_pa", "temps_avg_f",
                       "dir_avg_deg", "rain_inc_in"):
            self.assertIn(f"out_of_range:{column}", record["quality_flags"])

    def test_calm_wind_direction_becomes_no_direction(self):
        _, record = to_silver(bronze(dir_avg_deg=-1, vel_avg_mph=0))
        self.assertIsNone(record["dir_avg_deg"])
        self.assertEqual(record["quality_flags"], ["calm_no_direction"])

    def test_other_impossible_direction_is_still_flagged(self):
        _, record = to_silver(bronze(dir_avg_deg=400))
        self.assertEqual(record["dir_avg_deg"], 400)
        self.assertIn("out_of_range:dir_avg_deg", record["quality_flags"])
        self.assertNotIn("calm_no_direction", record["quality_flags"])

    def test_min_above_max_is_flagged(self):
        _, record = to_silver(bronze(temps_min_f=50, temps_max_f=40))
        self.assertIn("min_above_max:temps", record["quality_flags"])


class TransformBatchTests(unittest.TestCase):
    def test_repeated_reading_keeps_later_line(self):
        records, rejects = transform_batch([
            bronze(id_=1, temps_avg_f=30.0),
            bronze(id_=2, raw_line="oops"),
            bronze(id_=3, temps_avg_f=31.0),
        ])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["bronze_id"], 3)
        self.assertEqual(records[0]["temps_avg_f"], 31.0)
        self.assertEqual(rejects, [{"bronze_id": 2, "reason": "invalid_json"}])

    def test_different_stations_are_separate_rows(self):
        records, _ = transform_batch([
            bronze(id_=1, station="wx_waverly"),
            bronze(id_=2, station="wx_east_st"),
        ])
        self.assertEqual(len(records), 2)

    def test_upsert_only_replaces_with_a_later_line(self):
        self.assertIn(
            "WHERE EXCLUDED.bronze_id > silver.weather.bronze_id",
            SILVER_UPSERT_SQL,
        )


class ProcessBatchTests(unittest.TestCase):
    def make_conn(self, bronze_rows, last_id=0):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (last_id,)
        cur.description = [(c,) for c in
                           ("id", "raw_line", "raw_bytes", "station", "ingestion_mode")]
        cur.fetchall.return_value = [
            (r["id"], r["raw_line"], r["raw_bytes"], r["station"], r["ingestion_mode"])
            for r in bronze_rows
        ]
        return conn, cur

    def test_batch_writes_and_checkpoint_commit_together(self):
        rows = [bronze(id_=11), bronze(id_=12, raw_line="")]
        conn, cur = self.make_conn(rows, last_id=10)
        self.assertEqual(process_batch(conn, batch_size=100), 2)
        self.assertEqual(cur.executemany.call_count, 2)
        last_call = cur.execute.call_args_list[-1]
        self.assertIn("UPDATE ops.transform_state", last_call[0][0])
        self.assertEqual(last_call[0][1], (12,))
        conn.commit.assert_called_once()

    def test_nothing_new_commits_nothing(self):
        conn, cur = self.make_conn([])
        self.assertEqual(process_batch(conn, batch_size=100), 0)
        conn.commit.assert_not_called()
        cur.executemany.assert_not_called()

    def test_error_rolls_back_everything(self):
        conn, cur = self.make_conn([bronze(id_=1)])
        cur.executemany.side_effect = RuntimeError("db down")
        with self.assertRaises(RuntimeError):
            process_batch(conn, batch_size=100)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
