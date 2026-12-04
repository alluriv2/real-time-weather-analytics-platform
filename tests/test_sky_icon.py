import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import unquote

from weather_platform.dashboard import sky_icon as si


class MoonPhaseTests(unittest.TestCase):
    def test_known_full_moon(self):
        # Full moon: 2024-04-23 23:49 UTC.
        phase = si.moon_phase(datetime(2024, 4, 23, 23, 49, tzinfo=timezone.utc))
        self.assertAlmostEqual(phase, 0.5, delta=0.02)
        self.assertGreater(si.moon_lit_fraction(phase), 0.99)
        self.assertEqual(si.moon_name(phase), "Full moon")

    def test_known_new_moon(self):
        # New moon (total solar eclipse): 2024-04-08 18:21 UTC.
        phase = si.moon_phase(datetime(2024, 4, 8, 18, 21, tzinfo=timezone.utc))
        self.assertLess(min(phase, 1 - phase), 0.02)
        self.assertEqual(si.moon_name(phase), "New moon")
        self.assertIsNone(si.moon_lit_path(phase))

    def test_december_4_2026_is_waning_crescent(self):
        phase = si.moon_phase(datetime(2026, 12, 4, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(si.moon_name(phase), "Waning crescent moon")
        self.assertAlmostEqual(si.moon_lit_fraction(phase), 0.21, delta=0.03)

    def test_naive_time_counts_as_utc(self):
        naive = datetime(2026, 12, 4, 22, 30)
        aware = naive.replace(tzinfo=timezone.utc)
        self.assertEqual(si.moon_phase(naive), si.moon_phase(aware))

    def test_phase_stays_between_0_and_1(self):
        for year in (1990, 2000, 2026, 2050):
            phase = si.moon_phase(datetime(year, 6, 1, tzinfo=timezone.utc))
            self.assertGreaterEqual(phase, 0)
            self.assertLess(phase, 1)


class MoonShapeTests(unittest.TestCase):
    def test_waxing_is_lit_on_the_right(self):
        # First arc runs from the top to the bottom with sweep 1: right limb.
        self.assertIn("A 40 40 0 0 1 50 90", si.moon_lit_path(0.15))
        self.assertIn("A 40 40 0 0 1 50 90", si.moon_lit_path(0.4))

    def test_waning_is_lit_on_the_left(self):
        self.assertIn("A 40 40 0 0 0 50 90", si.moon_lit_path(0.6))
        self.assertIn("A 40 40 0 0 0 50 90", si.moon_lit_path(0.85))

    def test_crescent_and_gibbous_curve_opposite_ways(self):
        crescent = si.moon_lit_path(0.15)
        gibbous = si.moon_lit_path(0.35)
        self.assertTrue(crescent.endswith("0 0 0 50 10 Z"))
        self.assertTrue(gibbous.endswith("0 0 1 50 10 Z"))

    def test_quarter_has_straight_edge(self):
        self.assertIn("A 0.00 40", si.moon_lit_path(0.25))

    def test_names_follow_the_cycle(self):
        self.assertEqual(si.moon_name(0.1), "Waxing crescent moon")
        self.assertEqual(si.moon_name(0.25), "First quarter moon")
        self.assertEqual(si.moon_name(0.4), "Waxing gibbous moon")
        self.assertEqual(si.moon_name(0.6), "Waning gibbous moon")
        self.assertEqual(si.moon_name(0.75), "Last quarter moon")
        self.assertEqual(si.moon_name(0.99), "New moon")


class IconKeyTests(unittest.TestCase):
    def test_precipitation_and_fog_win_at_any_time(self):
        for tod in ("night", "dawn", "day", "dusk"):
            self.assertEqual(si.icon_key(tod, "rain", 12), "rain")
            self.assertEqual(si.icon_key(tod, "snow", 12), "snow")
            self.assertEqual(si.icon_key(tod, "fog", 12), "fog")

    def test_dry_night_is_moon(self):
        self.assertEqual(si.icon_key("night", "clear", 2), "moon")

    def test_dawn_and_dusk(self):
        self.assertEqual(si.icon_key("dawn", "clear", 7), "sunrise")
        self.assertEqual(si.icon_key("dusk", "clear", 17), "sunset")

    def test_overcast_day(self):
        self.assertEqual(si.icon_key("day", "overcast", 12, 5000, 50000), "overcast")

    def test_partly_cloudy_between_overcast_and_clear(self):
        # 50% of the clear-sky light: dimmer than clear, brighter than overcast.
        self.assertEqual(si.icon_key("day", "sunny", 12, 25000, 50000), "partly")

    def test_partly_cloudy_only_judged_midday(self):
        # Early and late the light changes fast and a clear sky reads dimmer
        # than its reference, so a clear sky stays a plain (warm) sun.
        self.assertEqual(si.icon_key("day", "sunny", 8, 37500, 50000), "sun-warm")
        self.assertEqual(si.icon_key("day", "sunny", 15, 37500, 50000), "sun-warm")
        self.assertEqual(si.icon_key("day", "sunny", 14, 25000, 50000), "sun-midday")
        self.assertEqual(si.icon_key("day", "sunny", 10, 25000, 50000), "partly")
        self.assertEqual(si.icon_key("day", "sunny", 13, 25000, 50000), "partly")

    def test_bright_day_is_not_partly_cloudy(self):
        self.assertEqual(si.icon_key("day", "sunny", 12, 45000, 50000), "sun-midday")

    def test_no_reference_means_plain_sun(self):
        self.assertEqual(si.icon_key("day", "sunny", 12, 25000, None), "sun-midday")
        self.assertEqual(si.icon_key("day", "sunny", 12, None, 50000), "sun-midday")

    def test_sun_colour_follows_the_clock(self):
        self.assertEqual(si.icon_key("day", "sunny", 9), "sun-warm")
        self.assertEqual(si.icon_key("day", "sunny", 10), "sun-midday")
        self.assertEqual(si.icon_key("day", "sunny", 14), "sun-midday")
        self.assertEqual(si.icon_key("day", "sunny", 15), "sun-warm")

    def test_every_result_is_a_known_key(self):
        for tod in ("night", "dawn", "day", "dusk"):
            for weather in ("clear", "sunny", "overcast", "rain", "snow", "fog"):
                self.assertIn(si.icon_key(tod, weather, 12, 25000, 50000), si.ICON_KEYS)


class DrawingTests(unittest.TestCase):
    def test_every_icon_is_valid_svg(self):
        for key in si.ICON_KEYS:
            for phase in (0.0, 0.1, 0.25, 0.5, 0.85):
                root = ET.fromstring(si.icon_svg(key, phase))
                self.assertTrue(root.tag.endswith("svg"), key)

    def test_new_moon_is_only_the_outline(self):
        svg = si.icon_svg("moon", 0.0)
        self.assertIn("<circle", svg)
        self.assertNotIn("clip-path", svg)

    def test_src_is_a_data_url_of_the_svg(self):
        src = si.icon_src("partly")
        self.assertTrue(src.startswith("data:image/svg+xml"))
        self.assertEqual(unquote(src.split(",", 1)[1]), si.icon_svg("partly"))

    def test_labels(self):
        self.assertEqual(si.icon_label("partly", 0.5), "Partly cloudy")
        self.assertEqual(si.icon_label("moon", 0.5), "Full moon")


class KeyFromClassTests(unittest.TestCase):
    def test_reads_icon_class(self):
        self.assertEqual(si.key_from_class("app sky tod-night wx-clear icon-moon page-now"), "moon")
        self.assertEqual(si.key_from_class("app sky icon-sun-warm page-now"), "sun-warm")

    def test_missing_or_unknown(self):
        self.assertIsNone(si.key_from_class(None))
        self.assertIsNone(si.key_from_class("app sky tod-day wx-sunny page-now"))
        self.assertIsNone(si.key_from_class("app icon-rainbow"))


if __name__ == "__main__":
    unittest.main()
