import unittest

from weather_platform.medallion.compare_api import (
    compare_history,
    compare_latest,
    history_lines,
    values_match,
)


def latest_row(station="wx_east_st", **overrides):
    row = {
        "station": station,
        "dt": "2026-12-04T00:50:00",
        "temperature": 45.8,
        "wind_speed": 7.1,
        "wind_direction": 313,
        "humidity": 79.5,
        "pressure": 981.43,
        "lux": 0,
        "rain_inches": 0,
    }
    row.update(overrides)
    return row


def bucket(ts, **overrides):
    row = {
        "bucket_ts": ts,
        "vel_avg_mph": 2.0,
        "temps_avg_f": 40.0,
        "tempb_avg_f": 45.0,
        "hum_avg_pct": 80.0,
        "pres_avg_pa": 100000.0,
        "lux_avg_lx": 0.0,
        "rain_inc_in": 0.0,
    }
    row.update(overrides)
    return row


class ValuesMatchTests(unittest.TestCase):
    def test_empty_on_both_sides_matches(self):
        self.assertTrue(values_match(None, None))

    def test_empty_on_one_side_differs(self):
        self.assertFalse(values_match(None, 1.0))
        self.assertFalse(values_match(1.0, None))

    def test_small_float_noise_matches(self):
        self.assertTrue(values_match(43.0941, 43.0949))
        self.assertTrue(values_match(100389.1, 100389.15))

    def test_real_differences_do_not_match(self):
        self.assertFalse(values_match(43.09, 43.15))


class CompareLatestTests(unittest.TestCase):
    def test_identical_rows(self):
        self.assertEqual(compare_latest([latest_row()], [latest_row()]), [])

    def test_calm_wind_is_reported_as_expected(self):
        lines = compare_latest(
            [latest_row(wind_direction=-1)],
            [latest_row(wind_direction=None)],
        )
        self.assertEqual(len(lines), 1)
        self.assertIn("expected", lines[0])

    def test_value_difference_is_reported(self):
        lines = compare_latest([latest_row()], [latest_row(pressure=900.0)])
        self.assertEqual(
            lines, ["wx_east_st: pressure old 981.43 vs new 900.0"]
        )

    def test_different_newest_reading_skips_value_checks(self):
        lines = compare_latest(
            [latest_row()],
            [latest_row(dt="2026-12-04T00:51:00", pressure=900.0)],
        )
        self.assertEqual(len(lines), 1)
        self.assertIn("newest reading", lines[0])

    def test_missing_station(self):
        lines = compare_latest([latest_row()], [])
        self.assertEqual(lines, ["wx_east_st: only in the old API"])


class CompareHistoryTests(unittest.TestCase):
    def test_identical_buckets(self):
        rows = [bucket("t1"), bucket("t2")]
        summary = compare_history(rows, [dict(r) for r in rows])
        self.assertEqual(summary["old_buckets"], 2)
        self.assertEqual(summary["only_old"], [])
        self.assertEqual(summary["only_new"], [])
        self.assertEqual(summary["field_differences"], {})

    def test_window_edges_show_as_one_sided_buckets(self):
        summary = compare_history(
            [bucket("t1"), bucket("t2")],
            [bucket("t2"), bucket("t3")],
        )
        self.assertEqual(summary["only_old"], ["t1"])
        self.assertEqual(summary["only_new"], ["t3"])

    def test_flagged_value_shows_as_field_difference(self):
        summary = compare_history(
            [bucket("t1", pres_avg_pa=-3500.0), bucket("t2")],
            [bucket("t1", pres_avg_pa=None), bucket("t2")],
        )
        self.assertEqual(summary["field_differences"], {"pres_avg_pa": ["t1"]})

    def test_lines_are_readable(self):
        summary = compare_history(
            [bucket("t1"), bucket("t2", temps_avg_f=50.0)],
            [bucket("t2"), bucket("t3")],
        )
        lines = history_lines("day", "wx_waverly", summary)
        self.assertEqual(lines[0], "day   wx_waverly: buckets old 2, new 2")
        self.assertIn("1 bucket(s) only in old: t1 .. t1", lines[1])
        self.assertIn("1 bucket(s) only in new: t3 .. t3", lines[2])
        self.assertIn("temps_avg_f: 1 bucket(s) differ", lines[3])


if __name__ == "__main__":
    unittest.main()
