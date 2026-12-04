import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import httpx
from dash import Dash, Input, Output, dcc, html, page_container
from flask import Response

from weather_platform.config import API_BASE_URL, DASH_HOST, DASH_PORT
from weather_platform.dashboard import weather_scene
from weather_platform.dashboard.common import (
    DEFAULT_STATION,
    STATION_LABELS,
    fetch_history,
    fetch_history_cached,
    fetch_latest,
    get_json,
    icon,
)


FONTS_URL = (
    "https://fonts.googleapis.com/css2?"
    "family=Inter:wght@400;500;600&family=Outfit:wght@200;300;400;500&display=swap"
)

app = Dash(
    __name__,
    use_pages=True,
    suppress_callback_exceptions=True,
    external_stylesheets=[FONTS_URL],
    title="Weather Analytics",
    update_title=None,
)

server = app.server


@server.route("/health/data")
def data_health():
    """
    Public data-freshness check for external uptime monitors.

    Only Dash is exposed through Nginx, so this relays the API's
    /health/data result: 200 when fresh, 503 when stale or unreachable.
    """
    try:
        with urllib.request.urlopen(
            f"{API_BASE_URL}/health/data",
            timeout=10,
        ) as response:
            body, status = response.read(), response.status
    except urllib.error.HTTPError as exc:
        body, status = exc.read(), exc.code
    except (urllib.error.URLError, TimeoutError, OSError):
        body = json.dumps({"detail": "Weather API unreachable."}).encode()
        status = 503

    return Response(body, status=status, mimetype="application/json")


# ---------------------------------------------------------
# Layout: sky layers behind a shared header and the page
# ---------------------------------------------------------

def sky_layers():
    return html.Div(
        [
            html.Div(className="fx stars"),
            html.Div(className="fx glow"),
            html.Div(
                [
                    html.Div(className="cloud c1"),
                    html.Div(className="cloud c2"),
                    html.Div(className="cloud c3"),
                ],
                className="fx clouds",
            ),
            html.Div(
                html.Div(
                    [
                        html.Div(className="rain"),
                        html.Div(className="snow"),
                    ],
                    id="precip-tilt",
                    className="precip-tilt",
                ),
                className="fx precip",
            ),
            html.Div(
                [
                    html.Div(className="band b1"),
                    html.Div(className="band b2"),
                    html.Div(className="band b3"),
                ],
                className="fx fog",
            ),
        ],
        className="sky-layer",
        **{"aria-hidden": "true"},
    )


header = html.Header(
    [
        dcc.Link(
            [icon("cloud"), "Weather Analytics"],
            href="/",
            className="brand",
        ),
        html.Nav(
            [
                dcc.Link("Now", href="/", id="nav-now", className="navlink"),
                dcc.Link(
                    "Trends",
                    href="/trends/temperature",
                    id="nav-trends",
                    className="navlink",
                ),
            ],
            className="navpill glass",
            **{"aria-label": "Pages"},
        ),
        html.Div(className="spacer"),
        html.Span(
            [html.Span(className="live-dot"), html.Span("Connecting…", id="live-text")],
            id="live-badge",
            className="live",
            role="status",
        ),
        html.Div(
            dcc.RadioItems(
                id="station-toggle",
                options=[
                    {"label": label, "value": value}
                    for value, label in STATION_LABELS.items()
                ],
                value=DEFAULT_STATION,
                className="seg glass",
                persistence=True,
                persistence_type="session",
            ),
            id="station-wrap",
            **{"aria-label": "Station"},
        ),
    ],
    className="topbar",
)


app.layout = html.Div(
    [
        dcc.Location(id="url"),
        dcc.Interval(id="scene-interval", interval=120_000),
        dcc.Interval(id="live-interval", interval=60_000),
        sky_layers(),
        html.Div(
            [
                header,
                page_container,
                html.Footer(
                    [
                        html.Span("Two personal weather stations · refreshed every 2 minutes"),
                        html.Span("Waverly and East Street"),
                    ],
                    className="foot",
                ),
            ],
            className="shell",
        ),
    ],
    id="app-root",
    className="app sky tod-night wx-clear",
)


# ---------------------------------------------------------
# Navigation state
# ---------------------------------------------------------

@app.callback(
    Output("nav-now", "className"),
    Output("nav-trends", "className"),
    Output("station-wrap", "style"),
    Input("url", "pathname"),
)
def update_nav(pathname):
    on_trends = (pathname or "").startswith("/trends")
    return (
        "navlink" if on_trends else "navlink active",
        "navlink active" if on_trends else "navlink",
        # The station switch belongs to the Now page; Trends has its own.
        {"display": "none"} if on_trends else {},
    )


# ---------------------------------------------------------
# Live badge
# ---------------------------------------------------------

def describe_age(seconds: int) -> str:
    if seconds < 90:
        return "just now"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min ago"
    return f"{round(minutes / 60)} h ago"


@app.callback(
    Output("live-text", "children"),
    Output("live-badge", "className"),
    Input("live-interval", "n_intervals"),
)
def update_live_badge(_):
    try:
        payload = get_json("/health/data", timeout=5.0)
        age = int(payload.get("newest_observation_age_seconds", 0))
        return f"Live · updated {describe_age(age)}", "live"
    except httpx.HTTPStatusError:
        return "Data delayed", "live stale"
    except (httpx.HTTPError, ValueError):
        return "API unreachable", "live stale"


# ---------------------------------------------------------
# Sky scene: time of day + weather for the selected station
# ---------------------------------------------------------

def current_scene(station: str):
    """(tod, weather, record) for a station; night/clear if data is missing."""
    record = fetch_latest().get(station)
    if not record:
        return "night", "clear", None

    try:
        observed = datetime.fromisoformat(str(record.get("dt")))
    except ValueError:
        observed = datetime.now()

    lux = record.get("lux")
    tod = weather_scene.time_of_day(lux, observed.hour)

    recent_rain = None
    reference = None
    try:
        rain = fetch_history("day", station=station, metric="rainfall")
        if not rain.empty:
            cutoff = rain["bucket_ts"].max() - timedelta(minutes=10)
            recent_rain = float(rain.loc[rain["bucket_ts"] > cutoff, "rainfall"].sum())

        if tod == "day":
            week = fetch_history_cached(
                "week", station=station, metric="lux", ttl=1800
            )
            if not week.empty:
                reference = weather_scene.clear_sky_lux(
                    list(zip(week["bucket_ts"].dt.to_pydatetime(), week["lux"])),
                    observed,
                )
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Scene history unavailable: {exc}")

    weather = weather_scene.weather_state(
        temperature_f=record.get("temperature"),
        humidity=record.get("humidity"),
        wind_mph=record.get("wind_speed"),
        recent_rain_in=recent_rain,
        lux=lux,
        reference_lux=reference,
        tod=tod,
    )
    return tod, weather, record


@app.callback(
    Output("app-root", "className"),
    Output("precip-tilt", "style"),
    Input("scene-interval", "n_intervals"),
    Input("station-toggle", "value"),
    Input("url", "pathname"),
)
def update_scene(_, station, pathname):
    tod, weather, record = current_scene(station or DEFAULT_STATION)

    tilt = 0.0
    if record:
        tilt = weather_scene.rain_tilt_degrees(
            record.get("wind_speed"),
            record.get("wind_direction"),
        )

    page = "page-trends" if (pathname or "").startswith("/trends") else "page-now"
    return (
        f"app {weather_scene.scene_class(tod, weather)} {page}",
        {"transform": f"rotate({tilt}deg)"},
    )


if __name__ == "__main__":
    app.run(
        host=DASH_HOST,
        port=DASH_PORT,
        debug=True,
    )
