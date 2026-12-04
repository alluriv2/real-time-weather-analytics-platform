import unittest
from datetime import datetime

from weather_platform.dashboard import weather_scene as ws


class TimeOfDayTests(unittest.TestCase):
    def test_bright_is_day(self):
        self.assertEqual(ws.time_of_day(20000, 13), "day")

    def test_dim_morning_is_dawn(self):
        self.assertEqual(ws.time_of_day(300, 7), "dawn")

    def test_dim_evening_is_dusk(self):
        self.assertEqual(ws.time_of_day(300, 17), "dusk")

    def test_dark_is_night(self):
        self.assertEqual(ws.time_of_day(0, 2), "night")

    def test_missing_lux_falls_back_to_clock(self):
        self.assertEqual(ws.time_of_day(None, 12), "day")
        self.assertEqual(ws.time_of_day(None, 23), "night")


class ClearSkyTests(unittest.TestCase):
    def test_picks_brightest_reading_near_same_time(self):
        history = [
            (datetime(2026, 12, 1, 12, 10), 40000),
            (datetime(2026, 12, 2, 11, 50), 52000),
            (datetime(2026, 12, 3, 15, 0), 90000),  # outside the window
        ]
        now = datetime(2026, 12, 4, 12, 0)
        self.assertEqual(ws.clear_sky_lux(history, now), 52000)

    def test_window_wraps_midnight(self):
        history = [(datetime(2026, 12, 1, 23, 50), 3)]
        now = datetime(2026, 12, 4, 0, 10)
        self.assertEqual(ws.clear_sky_lux(history, now), 3)

    def test_none_when_nothing_close(self):
        history = [(datetime(2026, 12, 1, 6, 0), 100)]
        self.assertIsNone(ws.clear_sky_lux(history, datetime(2026, 12, 4, 18, 0)))


class WeatherStateTests(unittest.TestCase):
    base = dict(
        temperature_f=50,
        humidity=60,
        wind_mph=5,
        recent_rain_in=0,
        lux=50000,
        reference_lux=60000,
        tod="day",
    )

    def state(self, **changes):
        return ws.weather_state(**{**self.base, **changes})

    def test_rain(self):
        self.assertEqual(self.state(recent_rain_in=0.02), "rain")

    def test_cold_precipitation_is_snow(self):
        self.assertEqual(self.state(recent_rain_in=0.02, temperature_f=31), "snow")

    def test_fog(self):
        self.assertEqual(self.state(humidity=99, wind_mph=0.5), "fog")

    def test_humid_but_windy_is_not_fog(self):
        self.assertEqual(self.state(humidity=99, wind_mph=10), "sunny")

    def test_overcast_when_well_below_clear_sky(self):
        self.assertEqual(self.state(lux=9000), "overcast")

    def test_sunny_without_reference(self):
        self.assertEqual(self.state(lux=9000, reference_lux=None), "sunny")

    def test_dry_night_is_clear(self):
        self.assertEqual(self.state(tod="night", lux=0), "clear")

    def test_scene_class(self):
        self.assertEqual(ws.scene_class("dusk", "rain"), "sky tod-dusk wx-rain")
        self.assertEqual(ws.scene_class("bogus", "bogus"), "sky tod-night wx-clear")


class WindTests(unittest.TestCase):
    def test_compass(self):
        self.assertEqual(ws.compass_point(0), "N")
        self.assertEqual(ws.compass_point(315), "NW")
        self.assertEqual(ws.compass_point(359), "N")
        self.assertEqual(ws.compass_point(200), "SSW")
        self.assertIsNone(ws.compass_point(None))

    def test_compass_name(self):
        self.assertEqual(ws.compass_name(315), "northwest")
        self.assertEqual(ws.compass_name(170), "south")

    def test_compass_name_matches_the_16_point_label(self):
        self.assertEqual(ws.compass_name(107), "east-southeast")
        self.assertEqual(ws.compass_name(292), "west-northwest")
        self.assertEqual(ws.compass_name(20), "north-northeast")
        self.assertEqual(ws.compass_name(355), "north")
        self.assertIsNone(ws.compass_name(None))
        for degrees in range(0, 360, 5):
            point = ws.compass_point(degrees)
            self.assertEqual(ws.compass_name(degrees), ws.COMPASS_NAMES[point])

    def test_calm_and_description(self):
        self.assertTrue(ws.is_calm(0.2))
        self.assertFalse(ws.is_calm(None))
        self.assertEqual(ws.wind_description(6.2), "Light breeze")
        self.assertEqual(ws.wind_description(60), "Storm")

    def test_rain_tilt(self):
        # Wind from the west blows rain east (to the right): negative tilt.
        self.assertLess(ws.rain_tilt_degrees(10, 270), 0)
        # Wind from the east: positive tilt.
        self.assertGreater(ws.rain_tilt_degrees(10, 90), 0)
        self.assertEqual(ws.rain_tilt_degrees(100, 270), -25.0)
        self.assertEqual(ws.rain_tilt_degrees(0, 270), 0.0)


if __name__ == "__main__":
    unittest.main()


class LightRainTests(unittest.TestCase):
    def test_drizzle_is_light(self):
        # 0.01 in over 10 minutes is 0.06 in per hour.
        self.assertTrue(ws.is_light_rain(0.01, 10))

    def test_steady_rain_is_not_light(self):
        # 0.04 in over 10 minutes is 0.24 in per hour.
        self.assertFalse(ws.is_light_rain(0.04, 10))

    def test_cut_off_rate_counts_as_rain(self):
        self.assertFalse(ws.is_light_rain(0.1 / 6, 10))

    def test_no_rain_is_not_light(self):
        self.assertFalse(ws.is_light_rain(0, 10))
        self.assertFalse(ws.is_light_rain(None, 10))
