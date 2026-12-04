import unittest
from unittest.mock import MagicMock

from weather_platform.medallion.gold import (
    AGGREGATE_COLUMNS,
    AGGREGATES_SQL,
    LATEST_COLUMNS,
    LATEST_SQL,
    WINDOWS,
    refresh_aggregates,
    refresh_latest,
)


class GoldSqlTests(unittest.TestCase):
    def test_all_four_windows_match_the_live_aggregator(self):
        self.assertEqual(
            [(name, span) for name, _, span in WINDOWS],
            [("day", "1 day"), ("week", "7 days"),
             ("month", "30 days"), ("year", "365 days")],
        )
        for name, bucket, span in WINDOWS:
            self.assertIn(f"'{name}'::TEXT AS window_name", AGGREGATES_SQL)
            self.assertIn(f"INTERVAL '{span}'", AGGREGATES_SQL)

    def test_aggregates_read_silver_and_write_gold(self):
        self.assertIn("FROM silver.weather", AGGREGATES_SQL)
        self.assertIn("INSERT INTO gold.weather_aggregates", AGGREGATES_SQL)

    def test_every_aggregate_leaves_out_flagged_values(self):
        for column, func in AGGREGATE_COLUMNS:
            self.assertIn(
                f"{func}(CASE WHEN 'out_of_range:{column}' = ANY(w.quality_flags)",
                AGGREGATES_SQL,
            )

    def test_rain_is_summed_and_the_rest_averaged(self):
        funcs = dict(AGGREGATE_COLUMNS)
        self.assertEqual(funcs.pop("rain_inc_in"), "SUM")
        self.assertEqual(set(funcs.values()), {"AVG"})

    def test_latest_has_the_columns_the_api_serves(self):
        self.assertEqual(
            [name for name, _ in LATEST_COLUMNS],
            ["temperature", "wind_speed", "wind_direction", "humidity",
             "pressure", "lux", "rain_inches"],
        )

    def test_latest_pressure_is_hpa_from_silver(self):
        self.assertIn("w.pres_avg_hpa", LATEST_SQL)

    def test_latest_only_changes_when_the_reading_changes(self):
        self.assertIn("WHERE EXCLUDED.dt > gold.weather_latest.dt", LATEST_SQL)
        self.assertIn("IS DISTINCT FROM", LATEST_SQL)


class RefreshTests(unittest.TestCase):
    def test_aggregates_delete_and_insert_in_one_commit(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        refresh_aggregates(conn)
        statements = [c[0][0] for c in cur.execute.call_args_list]
        self.assertIn("DELETE FROM gold.weather_aggregates", statements[0])
        self.assertIs(statements[1], AGGREGATES_SQL)
        conn.commit.assert_called_once()

    def test_failed_refresh_keeps_previous_aggregates(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.execute.side_effect = [None, RuntimeError("boom")]
        with self.assertRaises(RuntimeError):
            refresh_aggregates(conn)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_latest_commits(self):
        conn = MagicMock()
        refresh_latest(conn)
        conn.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
