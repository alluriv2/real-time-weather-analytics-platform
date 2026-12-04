import math
from datetime import datetime, timedelta

import httpx
import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, callback, dcc, html, register_page

from weather_platform.dashboard import weather_scene as ws
from weather_platform.dashboard.common import (
    DEFAULT_STATION,
    STATION_LABELS,
    fetch_history,
    fetch_latest,
    icon,
)


register_page(
    __name__,
    path="/",
    title="Weather Analytics · Now",
)


CAP_ICON = "rgba(226,232,255,0.72)"
DASH = "—"

WIND_SCALE_MAX_MPH = 40
PRESSURE_MIN_HPA = 980
PRESSURE_MAX_HPA = 1040


# ---------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------

def is_number(value) -> bool:
    return value is not None and not (isinstance(value, float) and math.isnan(value))


def fmt(value, decimals=1) -> str:
    if not is_number(value):
        return DASH
    return f"{value:,.{decimals}f}"


def clock(timestamp) -> str:
    return timestamp.strftime("%I:%M %p").lstrip("0")


def hour_label(timestamp) -> str:
    return timestamp.strftime("%I %p").lstrip("0")


def part_of_day(timestamp) -> str:
    hour = timestamp.hour
    if 5 <= hour < 12:
        part = "morning"
    elif 12 <= hour < 17:
        part = "afternoon"
    elif 17 <= hour < 21:
        part = "evening"
    else:
        part = "night"
    return f"{timestamp.strftime('%A')} {part}"


def parse_dt(raw):
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def value_near(frame, column, when, tolerance=timedelta(minutes=15)):
    """The reading closest to `when`, if one is within `tolerance`."""
    if frame.empty or column not in frame.columns:
        return None
    gaps = (frame["bucket_ts"] - when).abs()
    index = gaps.idxmin()
    if gaps[index] > tolerance:
        return None
    value = frame.at[index, column]
    return float(value) if is_number(value) else None


# ---------------------------------------------------------
# Static layout
# ---------------------------------------------------------

def card_cap(icon_name, text):
    return html.Span([icon(icon_name, CAP_ICON), text], className="cap")


layout = html.Div(
    [
        dcc.Interval(id="now-interval", interval=120_000),

        html.Section(id="now-hero", className="hero"),

        html.Section(
            [
                html.Div(
                    [
                        card_cap("clock", "Last 24 hours"),
                        dcc.Link("Temperature trends →", href="/trends/temperature"),
                    ],
                    className="daycard-head",
                ),
                dcc.Graph(
                    id="day-graph",
                    config={"displayModeBar": False},
                    style={"height": "110px", "marginTop": "14px"},
                ),
                html.Div(id="day-hours", className="hours"),
            ],
            className="daycard glass",
        ),

        html.Div(id="now-cards", className="cards"),
    ]
)


# ---------------------------------------------------------
# Pieces
# ---------------------------------------------------------

def build_hero(station, record, history):
    location = html.Div([icon("pin", "rgba(226,232,255,0.85)"), f"{STATION_LABELS.get(station, station)} station"], className="hero-loc")

    if not record:
        return [
            location,
            html.H1(DASH, className="hero-temp"),
            html.Div("Waiting for the latest reading", className="hero-sub"),
        ]

    temperature = record.get("temperature")
    if is_number(temperature):
        whole, decimal = f"{temperature:.1f}".split(".")
        temp_display = [whole, html.Span(f".{decimal}°", className="hero-dec")]
    else:
        temp_display = DASH

    observed = parse_dt(record.get("dt"))
    speed = record.get("wind_speed")
    if ws.is_calm(speed):
        wind = "calm"
    elif is_number(speed):
        point = ws.compass_point(record.get("wind_direction"))
        wind = f"wind {point + ' ' if point else ''}{speed:.0f} mph"
    else:
        wind = None

    parts = [part_of_day(observed) if observed else None]
    if is_number(record.get("humidity")):
        parts.append(f"{record['humidity']:.0f}% humidity")
    parts.append(wind)

    children = [
        location,
        html.H1(temp_display, className="hero-temp"),
        html.Div(" · ".join(p for p in parts if p), className="hero-sub"),
    ]

    if not history.empty and history["temperature"].notna().any():
        children.append(
            html.Div(
                [
                    html.Span(f"H {history['temperature'].max():.1f}°"),
                    html.Span(f"L {history['temperature'].min():.1f}°"),
                ],
                className="hero-hl",
            )
        )

    return children


def build_day_figure(history):
    figure = go.Figure()

    if not history.empty and history["temperature"].notna().any():
        series = history.dropna(subset=["temperature"])
        low, high = series["temperature"].min(), series["temperature"].max()
        pad = max((high - low) * 0.12, 0.5)

        figure.add_trace(
            go.Scatter(
                x=series["bucket_ts"],
                y=series["temperature"],
                mode="lines",
                line={"color": "#FFFFFF", "width": 2.5, "shape": "spline", "smoothing": 0.6},
                fill="tozeroy",
                fillgradient={
                    "type": "vertical",
                    "colorscale": [[0, "rgba(255,255,255,0)"], [1, "rgba(255,255,255,0.22)"]],
                },
                hovertemplate="%{x|%-I:%M %p}<br><b>%{y:.1f}°F</b><extra></extra>",
            )
        )
        figure.update_yaxes(range=[low - pad, high + pad])

    figure.update_layout(
        margin={"l": 0, "r": 0, "t": 4, "b": 0},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        showlegend=False,
        hovermode="x",
        hoverlabel={"bgcolor": "rgba(255,255,255,0.95)", "bordercolor": "rgba(0,0,0,0)", "font": {"family": "Inter", "color": "#0B1430"}},
        xaxis={"visible": False, "fixedrange": True},
        yaxis={"visible": False, "fixedrange": True},
    )
    return figure


def build_hours(history):
    if history.empty:
        return []

    last = history["bucket_ts"].max()
    cells = []
    for steps_back in range(8, -1, -1):
        when = last - timedelta(hours=3 * steps_back)
        value = value_near(history, "temperature", when)
        cells.append(
            html.Div(
                [
                    html.Div("Now" if steps_back == 0 else hour_label(when), className="hour-t"),
                    html.Div(f"{value:.0f}°" if value is not None else DASH, className="hour-v"),
                ]
            )
        )
    return cells


def change_over(history, column, hours=3):
    """Latest minus the value `hours` ago, or None."""
    if history.empty or column not in history.columns:
        return None
    last = history["bucket_ts"].max()
    now_value = value_near(history, column, last)
    then_value = value_near(history, column, last - timedelta(hours=hours))
    if now_value is None or then_value is None:
        return None
    return now_value - then_value


def wind_speed_card(record):
    speed = record.get("wind_speed") if record else None
    calm = ws.is_calm(speed)
    share = min(max(speed or 0, 0) / WIND_SCALE_MAX_MPH, 1) * 100 if is_number(speed) else 0

    return dcc.Link(
        [
            card_cap("wind", "Wind speed"),
            html.Div(
                ["Calm"] if calm else [fmt(speed), html.Span(" mph", className="unit")],
                className="big",
            ),
            html.Div(className="grow"),
            html.Div(
                [
                    html.Div(className="scale-fill", style={"width": f"{share:.0f}%"}),
                    html.Span(className="scale-knob", style={"left": f"{share:.0f}%"}),
                ],
                className="scale",
            ),
            html.Div(
                [html.Span(t) for t in ("Calm", "Breezy", "Strong", "Gale")],
                className="scale-labels",
            ),
            html.Div(ws.wind_description(speed), className="note"),
        ],
        href="/trends/wind_speed",
        className="card glass",
    )


def wind_direction_card(record):
    speed = record.get("wind_speed") if record else None
    degrees = record.get("wind_direction") if record else None
    calm = ws.is_calm(speed) or not is_number(degrees)

    if calm:
        value, note = "Calm", "No steady direction" if ws.is_calm(speed) else "No reading"
        rotation = 0
    else:
        value = ws.compass_point(degrees)
        note = f"{degrees:.0f}° · from the {ws.compass_name(degrees)}"
        rotation = degrees

    compass = html.Div(
        [
            html.Span("N", className="pt n"),
            html.Span("E", className="pt e"),
            html.Span("S", className="pt s"),
            html.Span("W", className="pt w"),
            html.Div(html.Span(className="tail"), className="needle", style={"transform": f"rotate({rotation}deg)"}),
        ],
        className="compass calm" if calm else "compass",
        role="img",
        **{"aria-label": "Wind is calm" if calm else f"Wind from {degrees:.0f} degrees"},
    )

    # Not a link: the API keeps no wind-direction history to chart.
    return html.Div(
        [
            card_cap("compass", "Wind direction"),
            html.Div(
                [
                    html.Div([html.Div(value, className="big"), html.Div(note, className="note", style={"marginTop": "6px"})]),
                    compass,
                ],
                className="split",
            ),
        ],
        className="card glass",
    )


def humidity_card(record, history):
    humidity = record.get("humidity") if record else None
    change = change_over(history, "humidity")

    if change is None:
        note = "Relative humidity"
    elif abs(change) < 2:
        note = "Steady over the last 3 h"
    else:
        note = f"{'Up' if change > 0 else 'Down'} {abs(change):.0f} points in the last 3 h"

    return dcc.Link(
        [
            card_cap("drop", "Humidity"),
            html.Div([fmt(humidity, 0), html.Span("%", className="unit")], className="big"),
            html.Div(className="grow"),
            html.Div(
                html.Div(className="bar-fill", style={"width": f"{min(max(humidity or 0, 0), 100):.0f}%"}),
                className="bar",
            ),
            html.Div(note, className="note"),
        ],
        href="/trends/humidity",
        className="card glass",
    )


def pressure_card(record, history):
    pressure = record.get("pressure") if record else None
    change = change_over(history, "pressure")

    if change is None:
        trend = "hPa"
    elif abs(change) < 0.5:
        trend = "hPa · steady"
    elif abs(change) < 2:
        trend = f"hPa · {'rising' if change > 0 else 'falling'} slowly"
    else:
        trend = f"hPa · {'rising' if change > 0 else 'falling'}"

    if is_number(pressure):
        clamped = min(max(pressure, PRESSURE_MIN_HPA), PRESSURE_MAX_HPA)
        middle = (PRESSURE_MIN_HPA + PRESSURE_MAX_HPA) / 2
        angle = (clamped - middle) / (PRESSURE_MAX_HPA - middle) * 90
    else:
        angle = 0

    return dcc.Link(
        [
            card_cap("gauge", "Pressure"),
            html.Div(
                [
                    html.Div([html.Div(fmt(pressure, 0), className="big"), html.Div(trend, className="note", style={"marginTop": "6px"})]),
                    html.Div(
                        [
                            html.Div(html.Div(className="gauge-needle", style={"transform": f"rotate({angle:.0f}deg)"}), className="gauge"),
                            html.Div([html.Span(str(PRESSURE_MIN_HPA)), html.Span(str(PRESSURE_MAX_HPA))], className="gauge-ends"),
                        ],
                        role="img",
                        **{"aria-label": f"Pressure gauge from {PRESSURE_MIN_HPA} to {PRESSURE_MAX_HPA} hectopascals"},
                    ),
                ],
                className="split bottom",
            ),
        ],
        href="/trends/pressure",
        className="card glass",
    )


def rainfall_card(history):
    bars, total, note = [], None, "No rain data"

    if not history.empty and "rainfall" in history.columns:
        rain = history.dropna(subset=["rainfall"])
        total = float(rain["rainfall"].sum())
        last = history["bucket_ts"].max()

        sums = []
        for block in range(11, -1, -1):
            end = last - timedelta(hours=2 * block)
            start = end - timedelta(hours=2)
            mask = (rain["bucket_ts"] > start) & (rain["bucket_ts"] <= end)
            sums.append(float(rain.loc[mask, "rainfall"].sum()))

        peak = max(sums) or 1
        bars = [
            html.Span(
                className="rbar wet" if amount > 0 else "rbar",
                style={"height": f"{max(amount / peak * 100, 8):.0f}%"},
            )
            for amount in sums
        ]

        wet = rain[rain["rainfall"] > 0]
        if wet.empty:
            note = "Dry for the last 24 h"
        elif wet["bucket_ts"].max() >= last - timedelta(minutes=10):
            note = "Raining now"
        else:
            note = f"Last 24 h · dry since {clock(wet['bucket_ts'].max())}"

    return dcc.Link(
        [
            card_cap("rain", "Rainfall"),
            html.Div([fmt(total, 2), html.Span(" in", className="unit")], className="big"),
            html.Div(className="grow"),
            html.Div(bars, className="rbars", **{"aria-hidden": "true"}),
            html.Div(note, className="note"),
        ],
        href="/trends/rainfall",
        className="card glass",
    )


def sun_position(observed):
    """Pixel position on the sun-path arc, by clock time (6 AM to 6 PM)."""
    if observed is None:
        return 10, 54, True
    progress = (observed.hour + observed.minute / 60 - 6) / 12
    if 0 <= progress <= 1:
        angle = math.pi * progress
        return 52 - 48 * math.cos(angle), 44 - 36 * math.sin(angle), False
    return (10 if progress < 0 else 94), 54, True


def light_card(record, history):
    lux = record.get("lux") if record else None
    observed = parse_dt(record.get("dt")) if record else None

    note = "Light level"
    if is_number(lux) and lux < ws.TWILIGHT_LUX:
        note = "Dark"
    if not history.empty and history["lux"].notna().any():
        peak_row = history.loc[history["lux"].idxmax()]
        if peak_row["lux"] >= ws.DAYLIGHT_LUX:
            peak = peak_row["lux"]
            peak_text = f"{peak / 1000:.0f}k" if peak >= 10_000 else f"{peak:,.0f}"
            note = f"{note} · peaked {peak_text} lx at {clock(peak_row['bucket_ts'])}"

    left, top, below = sun_position(observed)

    return dcc.Link(
        [
            card_cap("sun", "Light"),
            html.Div(
                [
                    html.Div([html.Div([fmt(lux, 0), html.Span(" lx", className="unit")], className="big"), html.Div(note, className="note", style={"marginTop": "6px"})]),
                    html.Div(
                        [
                            html.Div(className="arc"),
                            html.Div(className="horizon"),
                            html.Div(className="sun down" if below else "sun", style={"left": f"{left:.0f}px", "top": f"{top:.0f}px"}),
                        ],
                        className="sunpath",
                        **{"aria-hidden": "true"},
                    ),
                ],
                className="split bottom",
            ),
        ],
        href="/trends/lux",
        className="card glass",
    )


# ---------------------------------------------------------
# Callback
# ---------------------------------------------------------

@callback(
    Output("now-hero", "children"),
    Output("day-graph", "figure"),
    Output("day-hours", "children"),
    Output("now-cards", "children"),
    Input("now-interval", "n_intervals"),
    Input("station-toggle", "value"),
)
def update_now(_, station):
    station = station or DEFAULT_STATION
    record = fetch_latest().get(station)

    try:
        history = fetch_history("day", station=station)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Unable to retrieve 24-hour history: {exc}")
        history = pd.DataFrame()

    if not history.empty:
        history = history[history["station"] == station].reset_index(drop=True)

    cards = [
        wind_speed_card(record),
        wind_direction_card(record),
        humidity_card(record, history),
        pressure_card(record, history),
        rainfall_card(history),
        light_card(record, history),
    ]

    return (
        build_hero(station, record, history),
        build_day_figure(history),
        build_hours(history),
        cards,
    )
