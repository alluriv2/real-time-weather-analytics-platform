import unittest
from unittest.mock import MagicMock, patch

from psycopg import sql

from weather_platform import api, config


def capturing_connection(rows=None, row=None):
    cursor = MagicMock()
    cursor.fetchall.return_value = rows if rows is not None else []
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    conn.__enter__.return_value = conn
    return conn, cursor


def rendered(query):
    """Render a psycopg SQL object without a database connection."""
    if isinstance(query, str):
        return query
    return query.as_string(None)


class TableNameTests(unittest.TestCase):
    def test_plain_table(self):
        self.assertEqual(
            rendered(api.table_name("weather_latest")),
            '"weather_latest"',
        )

    def test_schema_and_table(self):
        self.assertEqual(
            rendered(api.table_name("gold.weather_latest")),
            '"gold"."weather_latest"',
        )

    def test_quotes_keep_odd_names_harmless(self):
        self.assertEqual(
            rendered(api.table_name('x"; DROP TABLE weather; --')),
            '"x""; DROP TABLE weather; --"',
        )

    def test_rejects_bad_names(self):
        for bad in ("", "a.b.c", ".table", "schema."):
            with self.assertRaises(ValueError):
                api.table_name(bad)


class LiveDefaultsTests(unittest.TestCase):
    """The live API must keep reading exactly the tables it reads today."""

    def test_defaults_are_the_live_tables(self):
        with patch.dict("os.environ", {}, clear=True):
            import importlib
            fresh = importlib.reload(config)
            try:
                self.assertEqual(fresh.API_LATEST_TABLE, "weather_latest")
                self.assertEqual(
                    fresh.API_AGGREGATES_TABLE, "weather_aggregates"
                )
                self.assertEqual(
                    fresh.API_INGESTION_STATE_TABLE, "ingestion_state"
                )
                self.assertEqual(fresh.API_INGESTION_STATUS_MODE, "legacy")
            finally:
                importlib.reload(config)

    def test_latest_reads_the_configured_table(self):
        conn, cursor = capturing_connection(
            rows=[{"station": "wx_waverly", "dt": "2026-12-04T00:50:00"}]
        )
        with patch.object(api, "get_connection", return_value=conn), \
                patch.object(api, "LATEST_TABLE",
                             api.table_name("gold.weather_latest")):
            api.latest(station="wx_waverly", metric=None)

        query, params = cursor.execute.call_args.args
        text = rendered(query)
        self.assertIn('FROM "gold"."weather_latest"', text)
        self.assertIn("WHERE station = %s", text)
        self.assertEqual(params, ["wx_waverly"])

    def test_history_metric_query_uses_table_and_column(self):
        conn, cursor = capturing_connection(rows=[{"bucket_ts": "x"}])
        with patch.object(api, "get_connection", return_value=conn), \
                patch.object(api, "AGGREGATES_TABLE",
                             api.table_name("gold.weather_aggregates")):
            api.history(window="day", metric="pressure", station=None)

        query, params = cursor.execute.call_args.args
        text = rendered(query)
        self.assertIn('"pres_avg_pa" AS "pressure"', text)
        self.assertIn('FROM "gold"."weather_aggregates"', text)
        self.assertTrue(text.rstrip().endswith("ORDER BY bucket_ts, station;"))
        self.assertEqual(params, ["day"])

    def test_history_full_query_filters_station(self):
        conn, cursor = capturing_connection(rows=[{"bucket_ts": "x"}])
        with patch.object(api, "get_connection", return_value=conn):
            api.history(window="week", metric=None, station="wx_east_st")

        query, params = cursor.execute.call_args.args
        text = rendered(query)
        self.assertIn('FROM "weather_aggregates"', text)
        self.assertIn("AND station = %s", text)
        self.assertEqual(params, ["week", "wx_east_st"])

    def test_health_data_reads_the_configured_table(self):
        conn, cursor = capturing_connection(row={"age_seconds": 5})
        with patch.object(api, "get_connection", return_value=conn):
            api.health_data()

        self.assertIn(
            'FROM "weather_latest"',
            rendered(cursor.execute.call_args.args[0]),
        )


class IngestionStatusTests(unittest.TestCase):
    def test_legacy_mode_reads_the_watermark_table(self):
        conn, cursor = capturing_connection(rows=[])
        with patch.object(api, "get_connection", return_value=conn), \
                patch.object(api, "API_INGESTION_STATUS_MODE", "legacy"):
            result = api.ingestion_status()

        self.assertIn(
            'FROM "ingestion_state"',
            rendered(cursor.execute.call_args.args[0]),
        )
        self.assertEqual(result["stations"], [])
        self.assertIn("reconciliation_schedule", result)

    def test_medallion_mode_reports_each_layer(self):
        stations = [{"station": "wx_waverly", "silver_latest_dt": "x"}]
        layers = {"silver_pending_lines": 0}
        conn, cursor = capturing_connection(rows=stations, row=layers)
        with patch.object(api, "get_connection", return_value=conn), \
                patch.object(api, "API_INGESTION_STATUS_MODE", "medallion"):
            result = api.ingestion_status()

        self.assertEqual(result["pipeline"], "medallion")
        self.assertEqual(result["stations"], stations)
        self.assertEqual(result["layers"], layers)
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(
            queries,
            [api.MEDALLION_STATIONS_SQL, api.MEDALLION_PIPELINE_SQL],
        )

    def test_medallion_status_reads_only_medallion_schemas(self):
        for query in (api.MEDALLION_STATIONS_SQL, api.MEDALLION_PIPELINE_SQL):
            for table in ("FROM weather_latest", "FROM weather ",
                          "FROM ingestion_state"):
                self.assertNotIn(table, query)

    def test_medallion_status_database_error_returns_500(self):
        with patch.object(api, "get_connection",
                          side_effect=api.psycopg.Error("down")), \
                patch.object(api, "API_INGESTION_STATUS_MODE", "medallion"):
            with self.assertRaises(api.HTTPException) as ctx:
                api.ingestion_status()
        self.assertEqual(ctx.exception.status_code, 500)


class MetricsTests(unittest.TestCase):
    def test_metrics_read_the_configured_watermark_table(self):
        conn, cursor = capturing_connection(rows=[])
        with patch.object(api, "get_connection", return_value=conn), \
                patch.object(api, "INGESTION_STATE_TABLE",
                             api.table_name("ops.ingestion_state")):
            api.refresh_ingestion_metrics()

        self.assertIn(
            'FROM "ops"."ingestion_state"',
            rendered(cursor.execute.call_args.args[0]),
        )


if __name__ == "__main__":
    unittest.main()
