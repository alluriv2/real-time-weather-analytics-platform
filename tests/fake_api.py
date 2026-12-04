"""
A stand-in for the weather API (api-v2), for previewing the dashboard locally.

It answers the three requests the dashboard makes, in the same format as
the real API, with made-up but realistic readings for both stations:

    /latest        latest reading per station
    /history       bucketed history (day, week, month, year)
    /health/data   data freshness

Nothing here touches a database or the real API. Pick the sky scene to
preview with FAKE_SCENE (default: day):

    day, morning, afternoon, partly, dawn, dusk (or evening), night,
    night-rain, rain, drizzle, snow, fog, overcast, live

"live" follows the real clock in New York time (FAKE_TZ to change it):
the data runs up to the current minute, so the sky changes through the
afternoon, sunset and night as you watch. The weather is left natural.

Run it next to the dashboard and point the dashboard's API_BASE_URL at it:

    FAKE_SCENE=rain python tests/fake_api.py      # listens on port 8000

FAKE_DATA_AGE sets how many minutes old the newest reading is (default
0.75). Past 30 minutes /health/data answers 503, like the real API does
when the pipeline has stalled:

    FAKE_DATA_AGE=45 python tests/fake_api.py     # "Data delayed" badge
"""

from __future__ import annotations

import math
import os
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, HTTPException, Query

SCENE = os.getenv("FAKE_SCENE", "day").strip().lower()
PORT = int(os.getenv("FAKE_API_PORT", "8000"))

# The moment "now" is in each scene: a time of day that suits it.
SCENE_TIMES = {
    "day": (13, 20),
    "morning": (9, 10),     # clear: the warmer morning sun
    "afternoon": (15, 40),  # clear: the warmer afternoon sun
    "partly": (12, 30),     # daylight dimmed by passing cloud
    "night": (2, 10),
    "night-rain": (2, 10),  # steady rain in the dark
    "rain": (15, 5),
    "drizzle": (10, 30),
    "snow": (11, 40),
    "fog": (8, 15),
    "overcast": (12, 30),
    "dawn": (6, 50),      # twilight before sunrise
    "dusk": (16, 55),     # twilight after sunset
}
SCENE_ALIASES = {"evening": "dusk"}
SCENE = SCENE_ALIASES.get(SCENE, SCENE)
LIVE = SCENE == "live"
if SCENE not in SCENE_TIMES and not LIVE:
    raise SystemExit(f"Unknown FAKE_SCENE {SCENE!r}; use one of {', '.join(SCENE_TIMES)}, live")

# The container's clock runs on UTC, so "live" reads the time in this zone.
TZ = ZoneInfo(os.getenv("FAKE_TZ", "America/New_York"))


def clock_now() -> datetime:
    """The current minute in TZ, as naive local time like the real API's."""
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


if LIVE:
    NOW = clock_now()
else:
    NOW = clock_now().replace(hour=SCENE_TIMES[SCENE][0], minute=SCENE_TIMES[SCENE][1])


def refresh_now() -> datetime:
    """In "live", move NOW to the current minute; other scenes stay fixed."""
    global NOW
    if LIVE:
        NOW = clock_now()
    return NOW
DATA_AGE = timedelta(minutes=float(os.getenv("FAKE_DATA_AGE", "0.75")))
STALE_SECONDS = 1800  # the real API's default DATA_STALE_SECONDS

STATIONS = {
    # station id: (temperature offset °F, wind direction °)
    "wx_waverly": (0.0, 305),
    "wx_east_st": (1.2, 285),
}

# Window → (how far back, bucket size), as the real aggregates are stored.
WINDOWS = {
    "day": (timedelta(days=1), timedelta(minutes=1)),
    "week": (timedelta(days=7), timedelta(minutes=5)),
    "month": (timedelta(days=30), timedelta(minutes=15)),
    "year": (timedelta(days=365), timedelta(hours=1)),
}

HISTORY_METRIC_MAP = {
    "temperature": "temps_avg_f",
    "wind_speed": "vel_avg_mph",
    "humidity": "hum_avg_pct",
    "pressure": "pres_avg_pa",
    "lux": "lux_avg_lx",
    "rainfall": "rain_inc_in",
}


# ---------------------------------------------------------
# Made-up but plausible weather
# ---------------------------------------------------------

SUNRISE_HOUR = 7.05
SUNSET_HOUR = 16.67
TWILIGHT_MINUTES = 35       # light fades to zero over this long after sunset
TWILIGHT_START_LUX = 1500


def _wobble(t: datetime, seed: float) -> float:
    """Small deterministic noise in [-1, 1]."""
    x = t.timestamp() / 3600 + seed
    return math.sin(x * 1.7) * 0.6 + math.sin(x * 0.37 + seed) * 0.4


def _rand(n: float, seed: float) -> float:
    """A repeatable pseudo-random number in [0, 1) for each n."""
    x = math.sin(n * 12.9898 + seed * 78.233) * 43758.5453
    return x - math.floor(x)


def _drift(days: float, seed: float) -> float:
    """Smooth, irregular wandering in [0, 1]: random values joined by curves."""
    whole = math.floor(days)
    part = days - whole
    ease = part * part * (3 - 2 * part)
    return (1 - ease) * _rand(whole, seed) + ease * _rand(whole + 1, seed)


def _minutes_before_now(t: datetime) -> float:
    return (NOW - t).total_seconds() / 60


def sample(station: str, t: datetime, minutes: float = 1.0) -> dict:
    """One bucket of readings; rain is the total over the bucket."""
    offset, _ = STATIONS[station]
    hour = t.hour + t.minute / 60
    day = t.toordinal()
    days = t.timestamp() / 86_400  # smooth, for slow drifts
    seed = offset * 10
    season = math.cos((t.timetuple().tm_yday - 15) / 365 * 2 * math.pi)  # 1 in mid-January

    # Snow needs freezing air; night rain a mild night, so it stays rain.
    base = 52 - 20 * season + {"snow": -20, "night-rain": 12}.get(SCENE, 0)
    temperature = (
        base
        + offset * (0.3 + 1.1 * math.sin(days / 2.3))  # the gap between stations drifts, sometimes flips
        + 8 * math.sin((hour - 9) / 24 * 2 * math.pi)
        + 3 * math.sin(days / 4.3)
        + 0.6 * _wobble(t, seed)
    )

    humidity = 72 - 14 * math.sin((hour - 9) / 24 * 2 * math.pi) + 4 * _wobble(t, seed + 1)
    # Wind: weather systems that come and go irregularly over a day or
    # two, a little more wind in the afternoon, hour-to-hour gustiness.
    wind = max(
        0.0,
        2.5
        + 6.5 * _drift(days / 1.6, 11 + seed) ** 1.5
        + 1.0 * season
        + 1.0 * math.sin((hour - 9) / 24 * 2 * math.pi)
        + 1.0 * _wobble(t, seed + 2),
    )
    pressure = 101_350 + 900 * math.sin(days / 6.1) + 40 * _wobble(t, seed + 3)

    lux = 0.0
    # Early-December daylight in the Eastern time zone: about 7:05 AM to 4:40 PM.
    if SUNRISE_HOUR <= hour <= SUNSET_HOUR:
        lux = 62_000 * math.sin((hour - SUNRISE_HOUR) / (SUNSET_HOUR - SUNRISE_HOUR) * math.pi)
        if day % 4 == 0:  # a cloudy day now and then
            lux *= 0.35
    else:
        # Twilight: the sky keeps some light for a while after sunset (and
        # before sunrise), so the dashboard can show its dawn and dusk skies.
        minutes_from_sun = 60 * min(abs(hour - SUNSET_HOUR), abs(hour - SUNRISE_HOUR), 24 - hour + SUNRISE_HOUR)
        if minutes_from_sun < TWILIGHT_MINUTES:
            lux = TWILIGHT_START_LUX * (1 - minutes_from_sun / TWILIGHT_MINUTES) ** 2

    # Showers on about one day in four, at a different time and strength
    # each day, and a little more or less at each station.
    rain_per_minute = 0.0
    if _rand(day, 3.1) > 0.74:
        start = 4 + 14 * _rand(day, 9.2)
        if start <= hour < start + 1 + 3 * _rand(day, 4.4):
            rain_per_minute = (0.0004 + 0.002 * _rand(day, 5.7)) * (0.75 + 0.5 * _rand(day, 7 + offset))

    # The scene shapes the last few hours.
    recent = _minutes_before_now(t)
    if 0 <= recent <= 180:
        if SCENE not in ("rain", "night-rain", "drizzle", "snow", "live"):
            rain_per_minute = 0.0  # keep dry scenes dry right now
        if SCENE in ("rain", "night-rain"):
            # Steady rain for the whole three hours, about 0.2-0.3 in/h.
            lux *= 0.25
            humidity = max(humidity, 93 + 3 * _wobble(t, seed + 5))
            rain_per_minute = 0.0042 + 0.0008 * _wobble(t, seed + 6)
        elif SCENE == "drizzle":
            # Light, steady drizzle, about 0.03 in/h, under a grey sky.
            lux *= 0.35
            humidity = max(humidity, 94 + 2 * _wobble(t, seed + 5))
            rain_per_minute = 0.0005 + 0.0001 * _wobble(t, seed + 6)
        elif SCENE == "snow":
            lux *= 0.25
            if recent <= 45:
                rain_per_minute = 0.0015
        elif SCENE == "fog":
            humidity = 99.0
            wind = 0.8
            lux *= 0.3
        elif SCENE == "overcast":
            lux *= 0.2
        elif SCENE == "partly":
            # Half the light of a clear day: dimmer than clear, brighter
            # than overcast, so the dashboard shows its partly cloudy sun.
            if day % 4 == 0:
                lux /= 0.35
            lux *= 0.5
        elif SCENE in ("day", "morning", "afternoon") and day % 4 == 0:
            lux /= 0.35  # keep the preview day bright

    return {
        "temps_avg_f": round(temperature, 2),
        "tempb_avg_f": round(temperature + 0.4, 2),
        "hum_avg_pct": round(min(100.0, max(20.0, humidity)), 1),
        "vel_avg_mph": round(wind, 2),
        "pres_avg_pa": round(pressure, 1),
        "lux_avg_lx": round(max(0.0, lux), 1),
        "rain_inc_in": round(rain_per_minute * minutes, 4),
    }


SUB_SAMPLES = 6  # readings averaged into each bucket (at most)


def bucket(station: str, start: datetime, step: timedelta) -> dict:
    """
    One aggregate bucket, built the way gold.py builds it: the average of
    the readings inside the bucket (rain: their sum). Readings are taken
    at up to SUB_SAMPLES evenly spaced times within the bucket.
    """
    minutes = step.total_seconds() / 60
    count = max(1, min(SUB_SAMPLES, int(minutes)))
    readings = [
        sample(station, start + step * (index / count), minutes / count)
        for index in range(count)
    ]
    row = {}
    for key in readings[0]:
        values = [reading[key] for reading in readings]
        if key == "rain_inc_in":
            row[key] = round(sum(values), 4)
        else:
            row[key] = round(sum(values) / count, 2)
    return row


@lru_cache(maxsize=8)
def history_rows(window: str, now: datetime) -> tuple[dict, ...]:
    span, step = WINDOWS[window]
    minutes = step.total_seconds() / 60
    rows = []
    t = NOW - span
    while t <= NOW:
        for station in STATIONS:
            rows.append({
                "window_name": window,
                "bucket_ts": t.isoformat(),
                "station": station,
                **bucket(station, t, step),
                "updated_at": NOW.isoformat(),
            })
        t += step
    return tuple(rows)


# ---------------------------------------------------------
# The API (same paths, parameters and shapes as api-v2)
# ---------------------------------------------------------

app = FastAPI(title="Fake weather API (local preview)")


@app.get("/health/data")
def health_data():
    age = round(DATA_AGE.total_seconds())
    if age > STALE_SECONDS:
        raise HTTPException(status_code=503, detail=f"Newest stored observation is {age} seconds old (limit {STALE_SECONDS}).")
    return {"status": "fresh", "newest_observation_age_seconds": age}


@app.get("/latest")
def latest(station: str | None = Query(default=None), metric: str | None = Query(default=None)):
    refresh_now()
    rows = []
    for name, (_, direction) in STATIONS.items():
        if station not in (None, "all", name):
            continue
        s = sample(name, NOW)
        rows.append({
            "station": name,
            "dt": (NOW - DATA_AGE).replace(second=0, microsecond=0).isoformat(),
            "temperature": s["temps_avg_f"],
            "wind_speed": s["vel_avg_mph"],
            "wind_direction": direction,
            "humidity": s["hum_avg_pct"],
            "pressure": round(s["pres_avg_pa"] / 100, 1),
            "lux": s["lux_avg_lx"],
            "rain_inches": s["rain_inc_in"],
            "updated_at": NOW.isoformat(),
        })
    if not rows:
        raise HTTPException(status_code=404, detail="No latest weather records found.")
    if metric:
        column = "rain_inches" if metric == "rainfall" else metric
        return [{"station": r["station"], "dt": r["dt"], metric: r.get(column)} for r in rows]
    return rows


@app.get("/history")
def history(window: str, metric: str | None = Query(default=None), station: str | None = Query(default=None)):
    if window not in WINDOWS:
        raise HTTPException(status_code=400, detail={"message": f"Unsupported window: {window}"})
    if metric is not None and metric not in HISTORY_METRIC_MAP:
        raise HTTPException(status_code=400, detail={"message": f"Unsupported history metric: {metric}"})

    rows = [r for r in history_rows(window, refresh_now()) if station in (None, "all", r["station"])]
    if not rows:
        raise HTTPException(status_code=404, detail="No historical weather records found.")
    if metric:
        column = HISTORY_METRIC_MAP[metric]
        return [{"bucket_ts": r["bucket_ts"], "station": r["station"], metric: r[column]} for r in rows]
    return rows


if __name__ == "__main__":
    print(f"Fake weather API · scene: {SCENE} · now: {NOW:%a %-I:%M %p} · port {PORT}")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
