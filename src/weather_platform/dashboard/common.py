"""
Shared helpers for the dashboard pages: API access, station names,
and small inline icons.
"""

from __future__ import annotations

import time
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


def station_label(station: str) -> str:
    return STATION_LABELS.get(station, station)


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
