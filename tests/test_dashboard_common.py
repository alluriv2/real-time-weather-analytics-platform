import unittest
from datetime import datetime, timedelta, timezone

from weather_platform.config import EAST_STREET_STATION, WAVERLY_STATION
from weather_platform.dashboard.common import (
    dew_point_f,
    difference_header,
    duration_text,
    light_transitions,
    paginate,
    signed_difference,
    station_short_label,
    strip_heights,
    strip_values,
    sun_day,
)


class SignedDifferenceTests(unittest.TestCase):
    def test_tiny_negative_shows_zero_without_sign(self):
        self.assertEqual(signed_difference(-0.04, 1, "°"), "0.0°")

    def test_tiny_positive_shows_zero_without_sign(self):
        self.assertEqual(signed_difference(0.04, 1, "°"), "0.0°")

    def test_exact_zero(self):
        self.assertEqual(signed_difference(0.0, 1, "°"), "0.0°")

    def test_negative_uses_minus_sign(self):
        self.assertEqual(signed_difference(-11.14, 1, "°"), "−11.1°")

    def test_positive_uses_plus_sign(self):
        self.assertEqual(signed_difference(1.26, 1, "°"), "+1.3°")

    def test_rounds_to_display_precision(self):
        self.assertEqual(signed_difference(-0.004, 2, " in"), "0.00 in")
        self.assertEqual(signed_difference(0.016, 2, " in"), "+0.02 in")

    def test_whole_numbers_and_thousands(self):
        self.assertEqual(signed_difference(-1234.4, 0, " lx"), "−1234 lx")
        self.assertEqual(signed_difference(-0.4, 0, " lx"), "0 lx")

    def test_cell_has_no_station_name(self):
        text = signed_difference(-11.1, 1, "°")
        self.assertNotIn("East", text)
        self.assertNotIn("Waverly", text)


class DifferenceHeaderTests(unittest.TestCase):
    def test_second_minus_first(self):
        self.assertEqual(
            difference_header(WAVERLY_STATION, EAST_STREET_STATION),
            "East St − Waverly",
        )

    def test_unknown_station_falls_back_to_its_id(self):
        self.assertEqual(station_short_label("wx_other"), "wx_other")


class PaginateTests(unittest.TestCase):
    ROWS = list(range(1, 32))  # 31 rows, like a 30-day table

    def test_first_page(self):
        rows, page, count = paginate(self.ROWS, 1)
        self.assertEqual((rows, page, count), (list(range(1, 11)), 1, 4))

    def test_middle_page(self):
        rows, page, count = paginate(self.ROWS, 2)
        self.assertEqual((rows, page, count), (list(range(11, 21)), 2, 4))

    def test_last_page_holds_the_remainder(self):
        rows, page, count = paginate(self.ROWS, 4)
        self.assertEqual((rows, page, count), ([31], 4, 4))

    def test_page_past_the_end_moves_to_last_page(self):
        self.assertEqual(paginate(self.ROWS, 9)[1:], (4, 4))

    def test_page_before_the_start_moves_to_first_page(self):
        self.assertEqual(paginate(self.ROWS, 0)[1:], (1, 4))
        self.assertEqual(paginate(self.ROWS, None)[1:], (1, 4))

    def test_exactly_one_full_page(self):
        self.assertEqual(paginate(list(range(10)), 1), (list(range(10)), 1, 1))

    def test_empty_table_is_one_empty_page(self):
        self.assertEqual(paginate([], 3), ([], 1, 1))


if __name__ == "__main__":
    unittest.main()


EASTERN = timezone(timedelta(hours=-5))
TWILIGHT = 5


def light_series(start, end, rise, set_, extra=None):
    """One reading a minute from start to end: bright between each day's rise and set."""
    times, lux = [], []
    when = start
    while when <= end:
        clock_time = (when.hour, when.minute)
        lit = rise <= clock_time < set_
        value = 20_000.0 if lit else 0.0
        if extra:
            value = extra(when, value)
        times.append(when)
        lux.append(value)
        when += timedelta(minutes=1)
    return times, lux


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=EASTERN)


class LightTransitionTests(unittest.TestCase):
    def test_finds_sunset_and_sunrise(self):
        times, lux = light_series(at(3, 13, 20), at(4, 13, 20), (7, 5), (16, 40))
        sunrises, sunsets = light_transitions(times, lux, TWILIGHT)
        self.assertEqual(sunsets, [at(3, 16, 40)])
        self.assertEqual(sunrises, [at(4, 7, 5)])

    def test_short_dark_spell_is_not_a_sunset(self):
        def storm(when, value):
            return 0.0 if at(4, 11, 0) <= when < at(4, 11, 10) else value

        times, lux = light_series(at(3, 13, 20), at(4, 13, 20), (7, 5), (16, 40), storm)
        sunrises, sunsets = light_transitions(times, lux, TWILIGHT)
        self.assertEqual(sunsets, [at(3, 16, 40)])
        self.assertEqual(sunrises, [at(4, 7, 5)])

    def test_missing_values_are_skipped(self):
        def gaps(when, value):
            return float("nan") if when.minute % 7 == 0 else value

        times, lux = light_series(at(3, 13, 20), at(4, 13, 20), (7, 5), (16, 40), gaps)
        sunrises, sunsets = light_transitions(times, lux, TWILIGHT)
        self.assertEqual(len(sunrises), 1)
        self.assertEqual(len(sunsets), 1)


class SunDayTests(unittest.TestCase):
    def test_afternoon_uses_yesterdays_sunset_as_estimate(self):
        times, lux = light_series(at(3, 13, 20), at(4, 13, 20), (7, 5), (16, 40))
        sun = sun_day(times, lux, TWILIGHT)
        self.assertEqual(sun["phase"], "day")
        self.assertEqual(sun["sunrise"], at(4, 7, 5))
        self.assertEqual(sun["sunset"], at(4, 16, 40))
        self.assertFalse(sun["sunrise_estimated"])
        self.assertTrue(sun["sunset_estimated"])
        self.assertEqual(sun["now"], at(4, 13, 20))

    def test_evening_shows_todays_measured_times(self):
        times, lux = light_series(at(3, 18, 30), at(4, 18, 30), (7, 5), (16, 40))
        sun = sun_day(times, lux, TWILIGHT)
        self.assertEqual(sun["phase"], "evening")
        self.assertEqual(sun["sunrise"], at(4, 7, 5))
        self.assertEqual(sun["sunset"], at(4, 16, 40))
        self.assertFalse(sun["sunrise_estimated"] or sun["sunset_estimated"])

    def test_after_midnight_estimates_the_coming_day(self):
        times, lux = light_series(at(3, 2, 10), at(4, 2, 10), (7, 5), (16, 40))
        sun = sun_day(times, lux, TWILIGHT)
        self.assertEqual(sun["phase"], "night")
        self.assertEqual(sun["sunrise"], at(4, 7, 5))
        self.assertEqual(sun["sunset"], at(4, 16, 40))
        self.assertTrue(sun["sunrise_estimated"] and sun["sunset_estimated"])

    def test_all_dark_gives_nothing(self):
        times, lux = light_series(at(3, 13, 20), at(4, 13, 20), (25, 0), (25, 0))
        self.assertIsNone(sun_day(times, lux, TWILIGHT))

    def test_no_readings_gives_nothing(self):
        self.assertIsNone(sun_day([], [], TWILIGHT))

    def test_only_part_of_a_day_gives_nothing(self):
        times, lux = light_series(at(4, 9, 0), at(4, 13, 20), (7, 5), (16, 40))
        self.assertIsNone(sun_day(times, lux, TWILIGHT))


class DurationTextTests(unittest.TestCase):
    def test_hours_and_minutes(self):
        self.assertEqual(duration_text(timedelta(hours=9, minutes=35)), "9 h 35 m")

    def test_under_an_hour(self):
        self.assertEqual(duration_text(timedelta(minutes=45)), "45 m")

    def test_never_negative(self):
        self.assertEqual(duration_text(timedelta(minutes=-5)), "0 m")


class StripValuesTests(unittest.TestCase):
    def test_slots_hold_means_oldest_first(self):
        end = at(4, 12, 0)
        times = [end - timedelta(minutes=m) for m in range(0, 24 * 60)]
        values = [float(t.hour) for t in times]
        slots = strip_values(times, values, end, hours=24, slots=24)
        self.assertEqual(len(slots), 24)
        self.assertAlmostEqual(slots[-1], 11 + 1 / 60)  # 11:01..12:00 (12:00 counts)
        self.assertAlmostEqual(slots[0], 12 * 59 / 60 + 13 / 60, places=6)

    def test_sum_and_empty_slots(self):
        end = at(4, 12, 0)
        times = [end - timedelta(minutes=10), end - timedelta(minutes=20)]
        slots = strip_values(times, [0.01, 0.02], end, hours=24, slots=24, how="sum")
        self.assertAlmostEqual(slots[-1], 0.03)
        self.assertIsNone(slots[0])

    def test_readings_outside_the_window_are_ignored(self):
        end = at(4, 12, 0)
        slots = strip_values([end + timedelta(minutes=1), end - timedelta(hours=25)], [5, 5], end)
        self.assertTrue(all(slot is None for slot in slots))


class StripHeightsTests(unittest.TestCase):
    def test_scaled_between_floor_and_one(self):
        self.assertEqual(strip_heights([0, 5, 10], low=0), [0.08, 0.54, 1.0])

    def test_missing_slots_are_zero(self):
        self.assertEqual(strip_heights([None, 4], low=0), [0.0, 1.0])

    def test_all_zero_is_the_floor(self):
        self.assertEqual(strip_heights([0, 0], low=0), [0.08, 0.08])

    def test_no_values(self):
        self.assertEqual(strip_heights([None, None]), [0.0, 0.0])


class DewPointTests(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(dew_point_f(77, 50), 56.9, places=0)
        self.assertAlmostEqual(dew_point_f(43, 56), 28.4, places=0)

    def test_saturated_air_equals_temperature(self):
        self.assertAlmostEqual(dew_point_f(50, 100), 50, places=1)

    def test_missing_inputs(self):
        self.assertIsNone(dew_point_f(None, 50))
        self.assertIsNone(dew_point_f(50, 0))


class LiveBadgeTests(unittest.TestCase):
    def test_fresh_shows_time_and_age(self):
        from weather_platform.dashboard.common import live_badge_text
        when = datetime(2026, 12, 4, 11, 42)
        self.assertEqual(live_badge_text("fresh", when, 180), "Live · Last Updated Dec 4, 11:42 AM · 3 min ago")
        self.assertEqual(live_badge_text("fresh", when, 30), "Live · Last Updated Dec 4, 11:42 AM · just now")

    def test_delayed_keeps_the_time(self):
        from weather_platform.dashboard.common import live_badge_text
        self.assertEqual(live_badge_text("delayed", datetime(2026, 12, 4, 9, 5)), "Data delayed · Last Updated Dec 4, 9:05 AM")
        self.assertEqual(live_badge_text("delayed", None), "Data delayed")
        self.assertEqual(live_badge_text("unreachable", None), "API unreachable")

    def test_newest_reading_time_picks_the_latest_station(self):
        from weather_platform.dashboard.common import newest_reading_time
        records = {
            "a": {"dt": "2026-12-04T11:40:00"},
            "b": {"dt": "2026-12-04T11:42:00"},
            "c": {"dt": None},
        }
        self.assertEqual(newest_reading_time(records), datetime(2026, 12, 4, 11, 42))
        self.assertIsNone(newest_reading_time({}))


class ThousandsTests(unittest.TestCase):
    """Light readings: full number below 1,000, 'K' with one decimal above."""

    def test_below_a_thousand_is_the_full_number(self):
        from weather_platform.dashboard.common import thousands
        self.assertEqual(thousands(0), "0")
        self.assertEqual(thousands(0.4), "0")
        self.assertEqual(thousands(450.2), "450")
        self.assertEqual(thousands(999.4), "999")

    def test_a_thousand_and_up_is_k_with_one_decimal(self):
        from weather_platform.dashboard.common import thousands
        self.assertEqual(thousands(999.6), "1.0K")
        self.assertEqual(thousands(1000), "1.0K")
        self.assertEqual(thousands(8432), "8.4K")
        self.assertEqual(thousands(12345), "12.3K")
        self.assertEqual(thousands(98765), "98.8K")

    def test_signed_difference_in_thousands(self):
        from weather_platform.dashboard.common import signed_thousands
        self.assertEqual(signed_thousands(1234, " lx"), "+1.2K lx")
        self.assertEqual(signed_thousands(-450.3, " lx"), "−450 lx")
        self.assertEqual(signed_thousands(-0.4, " lx"), "0 lx")
        self.assertEqual(signed_thousands(-12345, " lx"), "−12.3K lx")

    def test_ticks_are_round_and_cover_the_top(self):
        from weather_platform.dashboard.common import thousands_ticks
        values, labels = thousands_ticks(43000)
        self.assertEqual(values[0], 0)
        self.assertGreaterEqual(values[-1], 43000)
        self.assertEqual(labels[:3], ["0", "20K", "40K"])
        values, labels = thousands_ticks(900)
        self.assertEqual(labels[:3], ["0", "250", "500"])
        self.assertEqual(thousands_ticks(0), ([0.0], ["0"]))
