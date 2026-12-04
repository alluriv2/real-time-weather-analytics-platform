"""
Pick the dashboard's sky backdrop from station readings.

The stations report raw sensor values only, with no "cloudy" or "snow"
condition, so the scene is inferred:

- time of day comes from the light sensor (and the clock when the
  light reading is missing);
- rain or snow from the rain gauge over the last few minutes;
- fog from near-saturated, near-still air;
- overcast from daylight well below what a clear sky gave at the same
  time of day over the past week.

Clouds can't be detected at night (the light sensor reads 0 either
way), so a dry night is always shown as clear.

Everything here is pure, so it can be unit tested without the API.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta


# ---------------------------------------------------------
# Thresholds
# ---------------------------------------------------------

DAYLIGHT_LUX = 1500          # brighter than this: full day
TWILIGHT_LUX = 5             # between this and DAYLIGHT_LUX: dawn/dusk
SNOW_MAX_TEMP_F = 34.0       # precipitation at or below this: snow/sleet
FOG_MIN_HUMIDITY = 98.0
FOG_MAX_WIND_MPH = 2.0
OVERCAST_RATIO = 0.35        # daylight below 35% of clear-sky: overcast
CLEAR_SKY_WINDOW = timedelta(minutes=30)
CALM_MPH = 0.5
LIGHT_RAIN_IN_PER_HOUR = 0.1  # below this rate: light rain (drizzle)

TIMES_OF_DAY = ("night", "dawn", "day", "dusk")
WEATHER_STATES = ("clear", "sunny", "overcast", "rain", "snow", "fog")

COMPASS_POINTS = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)

COMPASS_NAMES = {
    "N": "north", "NNE": "north-northeast", "NE": "northeast", "ENE": "east-northeast",
    "E": "east", "ESE": "east-southeast", "SE": "southeast", "SSE": "south-southeast",
    "S": "south", "SSW": "south-southwest", "SW": "southwest", "WSW": "west-southwest",
    "W": "west", "WNW": "west-northwest", "NW": "northwest", "NNW": "north-northwest",
}

# Upper bound (mph, exclusive) → Beaufort-style description.
WIND_DESCRIPTIONS = (
    (1, "Calm"),
    (4, "Light air"),
    (8, "Light breeze"),
    (13, "Gentle breeze"),
    (19, "Moderate breeze"),
    (25, "Fresh breeze"),
    (32, "Strong breeze"),
    (39, "Near gale"),
    (47, "Gale"),
)


# ---------------------------------------------------------
# Time of day
# ---------------------------------------------------------

def time_of_day(lux: float | None, hour: int) -> str:
    """Night, dawn, day or dusk, from light level (clock as fallback)."""
    if lux is None or (isinstance(lux, float) and math.isnan(lux)):
        if 7 <= hour < 17:
            return "day"
        if 5 <= hour < 7:
            return "dawn"
        if 17 <= hour < 19:
            return "dusk"
        return "night"

    if lux >= DAYLIGHT_LUX:
        return "day"

    if lux >= TWILIGHT_LUX:
        return "dawn" if hour < 12 else "dusk"

    return "night"


# ---------------------------------------------------------
# Clear-sky reference
# ---------------------------------------------------------

def clear_sky_lux(
    history: list[tuple[datetime, float]],
    now: datetime,
) -> float | None:
    """
    Brightest light reading at about this time of day in the history.

    Over a week of data at least one day is usually clear, so the
    maximum within ±30 minutes of the current clock time is a fair
    stand-in for what a clear sky gives right now.
    """
    now_minutes = now.hour * 60 + now.minute
    window = CLEAR_SKY_WINDOW.total_seconds() / 60
    best = None

    for timestamp, lux in history:
        if lux is None:
            continue

        minutes = timestamp.hour * 60 + timestamp.minute
        distance = abs(minutes - now_minutes)
        distance = min(distance, 1440 - distance)

        if distance <= window and (best is None or lux > best):
            best = lux

    return best


# ---------------------------------------------------------
# Weather state
# ---------------------------------------------------------

def weather_state(
    *,
    temperature_f: float | None,
    humidity: float | None,
    wind_mph: float | None,
    recent_rain_in: float | None,
    lux: float | None,
    reference_lux: float | None,
    tod: str,
) -> str:
    """One of WEATHER_STATES, checked from most to least specific."""
    if recent_rain_in and recent_rain_in > 0:
        if temperature_f is not None and temperature_f <= SNOW_MAX_TEMP_F:
            return "snow"
        return "rain"

    if (
        humidity is not None
        and humidity >= FOG_MIN_HUMIDITY
        and (wind_mph or 0) <= FOG_MAX_WIND_MPH
    ):
        return "fog"

    if tod == "day":
        if (
            lux is not None
            and reference_lux
            and reference_lux >= DAYLIGHT_LUX
            and lux < OVERCAST_RATIO * reference_lux
        ):
            return "overcast"
        return "sunny"

    return "clear"


def is_light_rain(recent_rain_in: float | None, minutes: float) -> bool:
    """True when rain is falling, but slower than LIGHT_RAIN_IN_PER_HOUR.

    recent_rain_in is the total over the last `minutes`. No rain, or no
    reading, is not light rain.
    """
    if not recent_rain_in or recent_rain_in <= 0 or minutes <= 0:
        return False
    return recent_rain_in * 60 / minutes < LIGHT_RAIN_IN_PER_HOUR


def scene_class(tod: str, weather: str) -> str:
    """CSS classes for the sky layer in assets/style.css."""
    if tod not in TIMES_OF_DAY:
        tod = "night"
    if weather not in WEATHER_STATES:
        weather = "clear"
    return f"sky tod-{tod} wx-{weather}"


# ---------------------------------------------------------
# Wind helpers
# ---------------------------------------------------------

def is_calm(speed_mph: float | None) -> bool:
    return speed_mph is not None and speed_mph < CALM_MPH


def wind_description(speed_mph: float | None) -> str:
    if speed_mph is None:
        return "No reading"
    for upper, label in WIND_DESCRIPTIONS:
        if speed_mph < upper:
            return label
    return "Storm"


def compass_point(degrees: float | None) -> str | None:
    """16-point compass abbreviation for a bearing (wind *from*)."""
    if degrees is None:
        return None
    index = int(((degrees % 360) + 11.25) // 22.5) % 16
    return COMPASS_POINTS[index]


def compass_name(degrees: float | None) -> str | None:
    """Plain-English name for the same 16-point direction, e.g. 'east-southeast'."""
    point = compass_point(degrees)
    return COMPASS_NAMES[point] if point else None


def rain_tilt_degrees(
    speed_mph: float | None,
    direction_deg: float | None,
) -> float:
    """
    How far to tilt falling rain or snow, in CSS rotate() degrees.

    Wind direction is where the wind comes *from*; the rain is pushed
    toward the opposite side. Only the east-west part shows on screen.
    Stronger wind tilts more, up to 25 degrees.
    """
    if not speed_mph or direction_deg is None:
        return 0.0

    toward = math.radians((direction_deg + 180) % 360)
    magnitude = min(speed_mph * 1.5, 25.0)
    # Positive sin(toward) = blowing east = drops move right,
    # which is a counter-clockwise (negative) CSS rotation.
    return round(-math.sin(toward) * magnitude, 1)
