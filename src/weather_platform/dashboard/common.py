"""
Shared helpers for the dashboard pages: API access, station names,
and small inline icons.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx
import pandas as pd
from dash import html

from weather_platform.config import (
    API_BASE_URL,
    EAST_STREET_STATION,
    WAVERLY_STATION,
)


# ---------------------------------------------------------
# Stations
# ---------------------------------------------------------

STATION_LABELS = {
    WAVERLY_STATION: "Waverly",
    EAST_STREET_STATION: "East Street",
}

STATION_COLORS = {
    WAVERLY_STATION: "#FFFFFF",
    EAST_STREET_STATION: "#FCB36B",
}

DEFAULT_STATION = WAVERLY_STATION


# Shorter names for tight spots such as table headers.
STATION_SHORT_LABELS = {
    WAVERLY_STATION: "Waverly",
    EAST_STREET_STATION: "East St",
}


def station_label(station: str) -> str:
    return STATION_LABELS.get(station, station)


def station_short_label(station: str) -> str:
    return STATION_SHORT_LABELS.get(station, station_label(station))


def difference_header(first: str, second: str) -> str:
    """Header for a 'second minus first' column, e.g. 'East St − Waverly'."""
    return f"{station_short_label(second)} − {station_short_label(first)}"


def signed_difference(value: float, decimals: int, unit: str = "") -> str:
    """
    A difference with its sign, e.g. '+1.2°' or '−11.1°'.

    The value is rounded to display precision before the sign is chosen,
    so a tiny difference shows as '0.0°' and never as '−0.0°'.
    """
    rounded = round(float(value), decimals)
    if rounded == 0:
        return f"{0:.{decimals}f}{unit}"
    sign = "+" if rounded > 0 else "−"
    return f"{sign}{abs(rounded):.{decimals}f}{unit}"



def thousands(value: float) -> str:
    """
    A light reading the way the dashboard shows it: the full number below
    1,000 ('450') and thousands with one decimal from there up ('12.3K').

    Rounding comes first, so 999.6 shows as '1.0K', never as '1000'.
    """
    whole = round(float(value))
    if abs(whole) < 1000:
        return f"{abs(whole) if whole == 0 else whole:d}"
    return f"{float(value) / 1000:.1f}K"


def signed_thousands(value: float, unit: str = "") -> str:
    """A light difference with its sign, e.g. '+1.2K lx' or '−450 lx'."""
    whole = round(float(value))
    if whole == 0:
        return f"0{unit}"
    sign = "+" if whole > 0 else "−"
    return f"{sign}{thousands(abs(float(value)))}{unit}"


def thousands_ticks(top: float, count: int = 4) -> tuple[list[float], list[str]]:
    """
    Round tick values from 0 up past `top`, labelled like thousands() but
    without a trailing '.0' ('0', '500', '20K', '2.5K').
    """
    if not top or top <= 0 or top != top:
        return [0.0], ["0"]
    raw = top / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    values = [step * index for index in range(int(top // step) + 2)]
    labels = [thousands(v).replace(".0K", "K") for v in values]
    return values, labels

TABLE_PAGE_SIZE = 10


# ---------------------------------------------------------
# Small 24-hour strips and dew point for the Now cards
# ---------------------------------------------------------

def strip_values(times, values, end, hours=24, slots=48, how="mean"):
    """
    The `hours` before `end` cut into `slots` equal slots, oldest first.

    Each slot holds the mean (or, with how="sum", the total) of the
    readings in it, or None when it has none. A reading exactly at a
    slot's end belongs to that slot, so the newest reading counts.
    """
    width = timedelta(hours=hours) / slots
    start = end - timedelta(hours=hours)
    buckets = [[] for _ in range(slots)]
    for when, value in zip(times, values):
        if value is None or value != value or when <= start or when > end:
            continue
        index = min(slots - 1, int((when - start - timedelta(microseconds=1)) / width))
        buckets[index].append(float(value))
    if how == "sum":
        return [sum(bucket) if bucket else None for bucket in buckets]
    return [sum(bucket) / len(bucket) if bucket else None for bucket in buckets]


def strip_heights(values, low=None, high=None, floor=0.08):
    """
    Bar heights between `floor` and 1 for strip values, scaled from `low`
    to `high` (default: the values' own range). Missing slots are 0.
    """
    present = [value for value in values if value is not None]
    if not present:
        return [0.0 for _ in values]
    low = min(present) if low is None else low
    high = max(present) if high is None else high
    span = high - low
    heights = []
    for value in values:
        if value is None:
            heights.append(0.0)
        elif span <= 0:
            heights.append(1.0 if value > 0 else floor)
        else:
            share = min(max((value - low) / span, 0.0), 1.0)
            heights.append(floor + (1 - floor) * share)
    return heights


def dew_point_f(temperature_f, humidity_pct):
    """Dew point in °F from air temperature (°F) and relative humidity (%)."""
    if temperature_f is None or humidity_pct is None or humidity_pct <= 0:
        return None
    celsius = (temperature_f - 32) * 5 / 9
    a, b = 17.62, 243.12  # Magnus coefficients over water
    gamma = math.log(humidity_pct / 100) + a * celsius / (b + celsius)
    dew_c = b * gamma / (a - gamma)
    return dew_c * 9 / 5 + 32


# ---------------------------------------------------------
# Sunrise and sunset, measured by the light sensor
# ---------------------------------------------------------

# Light that dips or flickers for less than this (a passing storm cloud,
# a car's headlights) is not treated as sunrise or sunset.
SUN_MIN_RUN = timedelta(minutes=20)


def light_transitions(times, lux, threshold, min_run=SUN_MIN_RUN):
    """
    When the light crossed `threshold`: (sunrises, sunsets), oldest first.

    A sunrise is the first reading at or above the threshold after a dark
    spell, and a sunset the first reading below it after a light spell.
    Spells shorter than `min_run` in the middle of the series are folded
    into their neighbours. Readings without a value are skipped.
    """
    runs = []  # [lit, first time, last time]
    for when, value in zip(times, lux):
        if value is None or value != value:  # None or NaN
            continue
        lit = value >= threshold
        if runs and runs[-1][0] == lit:
            runs[-1][2] = when
        else:
            runs.append([lit, when, when])

    for index in range(1, len(runs) - 1):
        run = runs[index]
        if runs[index + 1][1] - run[1] < min_run:
            run[0] = not run[0]

    merged = []
    for run in runs:
        if merged and merged[-1][0] == run[0]:
            merged[-1][2] = run[2]
        else:
            merged.append(list(run))

    sunrises, sunsets = [], []
    for previous, current in zip(merged, merged[1:]):
        (sunrises if current[0] else sunsets).append(current[1])
    return sunrises, sunsets


def sun_day(times, lux, threshold, min_run=SUN_MIN_RUN):
    """
    The day to draw on the sun arc, from about 24 hours of light readings.

    Returns None when the readings show no sunrise or sunset, or a dict:
      phase: "day" (sun up), "evening" (set today) or "night" (before
             the next sunrise)
      sunrise, sunset: times; a time not yet seen is estimated from the
             one a day earlier, which moves by only a minute or two
      sunrise_estimated, sunset_estimated: True for estimated times
      now: the newest reading's time
    """
    times = list(times)
    lux = list(lux)
    readings = [(when, value) for when, value in zip(times, lux) if value is not None and value == value]
    if not readings:
        return None
    now, newest = readings[-1]
    up_now = newest >= threshold

    sunrises, sunsets = light_transitions(times, lux, threshold, min_run)
    last_rise = sunrises[-1] if sunrises else None
    last_set = sunsets[-1] if sunsets else None
    day = timedelta(days=1)

    if up_now:
        if last_rise is None or last_set is None:
            return None
        return {"phase": "day", "sunrise": last_rise, "sunset": last_set + day,
                "sunrise_estimated": False, "sunset_estimated": True, "now": now}

    if last_set is None or last_rise is None:
        return None
    if last_set.date() == now.date() and last_rise < last_set:
        return {"phase": "evening", "sunrise": last_rise, "sunset": last_set,
                "sunrise_estimated": False, "sunset_estimated": False, "now": now}
    return {"phase": "night", "sunrise": last_rise + day, "sunset": last_set + day,
            "sunrise_estimated": True, "sunset_estimated": True, "now": now}


def duration_text(span) -> str:
    """A timedelta as "9 h 33 m" (or "45 m" under an hour)."""
    minutes = max(0, round(span.total_seconds() / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} m" if hours else f"{minutes} m"


def paginate(rows: list, page: int, size: int = TABLE_PAGE_SIZE) -> tuple[list, int, int]:
    """
    One page of rows: (rows on that page, page number, page count).

    Pages are numbered from 1. A page outside the range is moved to the
    nearest valid page, and an empty list is a single empty page.
    """
    page_count = max(1, -(-len(rows) // size))
    page = min(max(1, int(page or 1)), page_count)
    start = (page - 1) * size
    return rows[start:start + size], page, page_count


# ---------------------------------------------------------
# API access
# ---------------------------------------------------------

# History columns returned by /history when no metric is given,
# mapped to the friendly names the pages use.
HISTORY_COLUMNS = {
    "temps_avg_f": "temperature",
    "vel_avg_mph": "wind_speed",
    "hum_avg_pct": "humidity",
    "pres_avg_pa": "pressure",
    "lux_avg_lx": "lux",
    "rain_inc_in": "rainfall",
}


def get_json(path: str, params: dict | None = None, timeout: float = 10.0):
    """GET an API path and return parsed JSON (raises httpx errors)."""
    response = httpx.get(
        f"{API_BASE_URL}{path}",
        params=params,
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def fetch_latest() -> dict[str, dict]:
    """Latest reading per station, keyed by station id. {} on failure."""
    try:
        records = get_json("/latest")
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Unable to retrieve latest weather data: {exc}")
        return {}

    return {record["station"]: record for record in records or []}


def fetch_history(
    window: str,
    *,
    station: str | None = None,
    metric: str | None = None,
    timeout: float = 20.0,
) -> pd.DataFrame:
    """
    Bucketed history as a DataFrame with friendly column names.

    Columns: bucket_ts (datetime), station, and either the one requested
    metric or every metric in HISTORY_COLUMNS. Pressure is converted
    from Pa to hPa. Returns an empty frame when there is no data;
    raises httpx errors for other failures so callers can report them.
    """
    params = {"window": window}
    if station and station != "all":
        params["station"] = station
    if metric:
        params["metric"] = metric

    try:
        records = get_json("/history", params, timeout=timeout)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return pd.DataFrame()
        raise

    frame = pd.DataFrame(records or [])
    if frame.empty:
        return frame

    frame = frame.rename(columns=HISTORY_COLUMNS)
    frame["bucket_ts"] = pd.to_datetime(frame["bucket_ts"], errors="coerce")

    for column in HISTORY_COLUMNS.values():
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")

    if "pressure" in frame.columns:
        frame["pressure"] = frame["pressure"] / 100

    return (
        frame
        .dropna(subset=["bucket_ts"])
        .sort_values(["station", "bucket_ts"])
        .reset_index(drop=True)
    )


_cache: dict[tuple, tuple[float, pd.DataFrame]] = {}


def fetch_history_cached(window: str, *, station: str, metric: str, ttl: float) -> pd.DataFrame:
    """fetch_history with a small in-process cache (for slow-changing data)."""
    key = (window, station, metric)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]

    frame = fetch_history(window, station=station, metric=metric)
    _cache[key] = (time.monotonic(), frame)
    return frame


# ---------------------------------------------------------
# Icons (inline SVG as <img>, white strokes)
# ---------------------------------------------------------

_ICON_PATHS = {
    "cloud": '<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/>',
    "pin": '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "wind": '<path d="M3 8h11a3 3 0 1 0-3-3M3 12h16a3 3 0 1 1-3 3M3 16h7"/>',
    "compass": '<circle cx="12" cy="12" r="9"/><path d="m15.5 8.5-2 5-5 2 2-5Z"/>',
    "drop": '<path d="M12 2.7 6.3 9a8 8 0 1 0 11.4 0Z"/>',
    "gauge": '<circle cx="12" cy="12" r="9"/><path d="m12 12 4-4"/>',
    "rain": '<path d="M16 13v8M8 13v8M12 15v8"/><path d="M20 16.6A5 5 0 0 0 18 7h-1.3A8 8 0 1 0 4 15.3"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "table": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 15h18M10 4v16"/>',
}


def icon(name: str, color: str = "white") -> html.Img:
    """A decorative stroke icon; screen readers skip it (alt="")."""
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' "
        f"stroke='{color}' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
        f"{_ICON_PATHS[name]}</svg>"
    ).replace('"', "'")
    return html.Img(
        src="data:image/svg+xml;utf8," + quote(svg),
        alt="",
        **{"aria-hidden": "true"},
    )


# ---------------------------------------------------------
# Live badge text
# ---------------------------------------------------------

def newest_reading_time(records: dict) -> datetime | None:
    """The newest observation time across the stations' latest readings."""
    times = []
    for record in (records or {}).values():
        try:
            times.append(datetime.fromisoformat(str(record.get("dt"))))
        except (TypeError, ValueError):
            continue
    return max(times) if times else None


def age_text(seconds: int) -> str:
    if seconds < 90:
        return "just now"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min ago"
    return f"{round(minutes / 60)} h ago"


def live_badge_text(state: str, reading_time: datetime | None, age_seconds: int | None = None) -> str:
    """The header badge: state is "fresh", "delayed" or "unreachable".

    Fresh:   "Live · Last Updated Dec 4, 11:42 AM · 3 min ago"
    Delayed: "Data delayed · Last Updated Dec 4, 11:42 AM" (the time is what
             tells you how far behind the data is)
    """
    when = f"{reading_time:%b} {reading_time.day}, {reading_time:%-I:%M %p}" if reading_time else None
    if state == "fresh":
        age = age_text(age_seconds or 0)
        return f"Live · Last Updated {when} · {age}" if when else f"Live · updated {age}"
    if state == "delayed":
        return f"Data delayed · Last Updated {when}" if when else "Data delayed"
    return "API unreachable"
