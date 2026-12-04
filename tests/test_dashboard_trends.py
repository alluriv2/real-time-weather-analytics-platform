import unittest
from unittest import mock

import pandas as pd
from dash import no_update

from weather_platform.config import EAST_STREET_STATION, WAVERLY_STATION
from weather_platform.dashboard import trends
from weather_platform.dashboard.trends import (
    METRIC_CONFIG,
    OPEN_TYPE,
    build_figure,
    daily_frame,
    hex_to_rgba,
    modal_action,
    panel_ids,
    table_note,
    trend_content,
    trend_panel,
)


def component_ids(component):
    """Every string id in a Dash component tree."""
    found = []
    stack = list(component) if isinstance(component, list) else [component]
    while stack:
        node = stack.pop()
        if isinstance(node, (list, tuple)):
            stack.extend(node)
            continue
        if not hasattr(node, "to_plotly_json"):
            continue
        node_id = getattr(node, "id", None)
        if isinstance(node_id, str):
            found.append(node_id)
        children = getattr(node, "children", None)
        if children is not None:
            stack.append(children)
        # dcc.Loading keeps the graph in children too; nothing else nests.
    return found


def history_frame():
    times = pd.date_range("2026-12-03 13:00", periods=24 * 60, freq="min", tz="-05:00")
    rows = []
    for station, offset in ((WAVERLY_STATION, 0.0), (EAST_STREET_STATION, 1.0)):
        for index, when in enumerate(times):
            rows.append({"bucket_ts": when, "station": station, "temperature": 30 + offset + (index % 120) / 10})
    return pd.DataFrame(rows)


class ModalActionTests(unittest.TestCase):
    def test_card_click_opens_on_its_metric(self):
        self.assertEqual(modal_action({"type": OPEN_TYPE, "metric": "humidity"}, 1), ("humidity", "modal open"))

    def test_redrawn_card_is_not_a_click(self):
        self.assertEqual(modal_action({"type": OPEN_TYPE, "metric": "humidity"}, 0), (no_update, no_update))

    def test_missing_value_changes_nothing(self):
        self.assertEqual(modal_action({"type": OPEN_TYPE, "metric": "humidity"}, None), (no_update, no_update))

    def test_unknown_metric_does_not_open(self):
        self.assertEqual(modal_action({"type": OPEN_TYPE, "metric": "wind_direction"}, 1), (no_update, no_update))

    def test_close_button_closes(self):
        self.assertEqual(modal_action("modal-close", 3), (no_update, "modal"))

    def test_backdrop_click_closes(self):
        self.assertEqual(modal_action("modal-backdrop", 1), (no_update, "modal"))

    def test_other_triggers_change_nothing(self):
        self.assertEqual(modal_action("something-else", 1), (no_update, no_update))


class PanelLayoutTests(unittest.TestCase):
    def test_ids_carry_the_prefix(self):
        ids = panel_ids("modal")
        self.assertEqual(ids["chart"], "modal-chart")
        self.assertTrue(all(value.startswith("modal-") for value in ids.values()))

    def test_two_prefixes_never_share_an_id(self):
        self.assertFalse(set(panel_ids("trend").values()) & set(panel_ids("modal").values()))

    def test_panel_contains_every_id(self):
        found = set(component_ids(trend_panel("modal")))
        self.assertTrue(set(panel_ids("modal").values()) <= found)

    def test_page_panel_is_titled_by_metric(self):
        panel = trend_panel("trend", metric="pressure")
        self.assertEqual(panel[0].data, "pressure")
        self.assertIn("Pressure", str(panel))


class TrendContentTests(unittest.TestCase):
    def test_unsupported_metric(self):
        figure, stats, eyebrow, table, note = trend_content("wind_direction", "day", "all")
        self.assertEqual((stats, eyebrow, table, note), ([], "", None, ""))

    def test_builds_chart_stats_and_table(self):
        with mock.patch.object(trends, "load", return_value=history_frame()):
            figure, stats, eyebrow, table, note = trend_content("temperature", "day", "all")
        self.assertEqual(len(figure.data), 2)
        self.assertEqual(len(stats), 4)  # two stations, high, low
        self.assertEqual(eyebrow, "Both stations · last 24 hours · one-minute averages")
        self.assertEqual(len(table["rows"]), 9)  # 3-hour rows over 24 hours
        self.assertEqual(note, table_note("temperature", "day"))

    def test_no_readings(self):
        with mock.patch.object(trends, "load", return_value=pd.DataFrame()):
            figure, stats, eyebrow, table, note = trend_content("temperature", "week", WAVERLY_STATION)
        self.assertEqual((stats, table, note), ([], None, ""))
        self.assertTrue(eyebrow.endswith("last 7 days"))


def year_frame(metric="wind_speed", days=3):
    times = pd.date_range("2026-12-01 00:00", periods=24 * days, freq="h", tz="-05:00")
    rows = []
    for station in (WAVERLY_STATION, EAST_STREET_STATION):
        for index, when in enumerate(times):
            rows.append({"bucket_ts": when, "station": station, metric: float(when.hour)})
    return pd.DataFrame(rows)


class DailyChartTests(unittest.TestCase):
    def test_one_row_per_station_per_day(self):
        daily = daily_frame(year_frame(), "wind_speed")
        self.assertEqual(len(daily), 2 * 3)
        first = daily.iloc[0]
        self.assertAlmostEqual(first["wind_speed"], 11.5)  # mean of hours 0..23
        self.assertEqual((first["low"], first["high"]), (0.0, 23.0))
        self.assertEqual(first["bucket_ts"].hour, 0)

    def test_rainfall_is_a_daily_total(self):
        daily = daily_frame(year_frame("rainfall"), "rainfall")
        self.assertAlmostEqual(daily.iloc[0]["rainfall"], sum(range(24)))
        self.assertNotIn("low", daily.columns)

    def test_missing_values_are_ignored(self):
        frame = year_frame()
        frame.loc[frame["bucket_ts"].dt.hour == 23, "wind_speed"] = float("nan")
        self.assertEqual(daily_frame(frame, "wind_speed").iloc[0]["high"], 22.0)

    def test_year_chart_has_band_and_average_per_station(self):
        figure = build_figure(year_frame(), "wind_speed", "year")
        self.assertEqual(len(figure.data), 6)
        averages = [trace for trace in figure.data if trace.hoverinfo != "skip"]
        self.assertEqual(len(averages), 2)
        self.assertEqual(len(averages[0].x), 3)

    def test_year_rain_chart_is_daily_bars(self):
        figure = build_figure(year_frame("rainfall"), "rainfall", "year")
        self.assertEqual([trace.type for trace in figure.data], ["bar", "bar"])
        self.assertEqual(len(figure.data[0].x), 3)

    def test_shorter_windows_keep_every_bucket(self):
        figure = build_figure(year_frame(), "wind_speed", "month")
        self.assertEqual(len(figure.data), 2)
        self.assertEqual(len(figure.data[0].x), 72)

    def test_year_eyebrow_says_daily(self):
        with mock.patch.object(trends, "load", return_value=year_frame()):
            _, _, eyebrow, _, _ = trend_content("wind_speed", "year", "all")
        self.assertIn("daily average and range", eyebrow)

    def test_hex_to_rgba(self):
        self.assertEqual(hex_to_rgba("#FCB36B", 0.16), "rgba(252,179,107,0.16)")
        self.assertEqual(hex_to_rgba("white", 0.5), "white")


class TableNoteTests(unittest.TestCase):
    def test_rainfall_says_totals(self):
        self.assertIn("totals", table_note("rainfall", "week"))

    def test_every_metric_and_window_has_a_note(self):
        for metric in METRIC_CONFIG:
            for window in trends.WINDOW_CONFIG:
                self.assertTrue(table_note(metric, window))


if __name__ == "__main__":
    unittest.main()


class TimeTextTests(unittest.TestCase):
    def test_short_windows_use_the_weekday(self):
        from datetime import datetime
        from weather_platform.dashboard.trends import time_text
        when = datetime(2026, 12, 4, 15, 5)
        self.assertEqual(time_text(when, "day"), "Fri 3:05 PM")
        self.assertEqual(time_text(when, "week"), "Fri 3:05 PM")

    def test_month_uses_the_date(self):
        from datetime import datetime
        from weather_platform.dashboard.trends import time_text
        self.assertEqual(time_text(datetime(2026, 11, 13, 15, 5), "month"), "Nov 13, 3:05 PM")

    def test_year_adds_the_year(self):
        from datetime import datetime
        from weather_platform.dashboard.trends import time_text
        self.assertEqual(time_text(datetime(2025, 12, 10, 9, 0), "year"), "Dec 10, 2025, 9:00 AM")


class LightInThousandsTests(unittest.TestCase):
    def test_value_text_uses_k_for_light_only(self):
        from weather_platform.dashboard.trends import value_text
        self.assertEqual(value_text("lux", 12345), "12.3K lx")
        self.assertEqual(value_text("lux", 450), "450 lx")
        self.assertEqual(value_text("pressure", 1016.54), "1016.5 hPa")

    def test_light_chart_ticks_and_hover_use_k(self):
        frame = year_frame("lux")
        frame["lux"] = frame["lux"] * 2000  # up to 46,000 lx
        for window in ("day", "month"):
            figure = build_figure(frame, "lux", window)
            self.assertIn("20K", list(figure.layout.yaxis.ticktext))
            hovers = [trace.hovertemplate for trace in figure.data if trace.hovertemplate]
            self.assertTrue(all("customdata" in hover for hover in hovers))

    def test_light_difference_column_uses_k(self):
        from weather_platform.dashboard.trends import table_data
        frame = year_frame("lux")
        frame.loc[frame["station"] == EAST_STREET_STATION, "lux"] += 1500
        data = table_data(frame, "lux", "day")
        self.assertEqual(data["rows"][0]["diff"], "+1.5K lx")
