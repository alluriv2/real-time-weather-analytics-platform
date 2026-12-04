import math
from datetime import datetime, timedelta, timezone

import httpx
import pandas as pd
import plotly.graph_objects as go
from dash import ALL, Input, Output, callback, clientside_callback, ctx, dcc, html, register_page

from weather_platform.dashboard import sky_icon
from weather_platform.dashboard import weather_scene as ws
from weather_platform.dashboard.common import (
    thousands,
    DEFAULT_STATION,
    STATION_LABELS,
    dew_point_f,
    duration_text,
    fetch_history,
    fetch_latest,
    icon,
    strip_heights,
    strip_values,
    sun_day,
)
from weather_platform.dashboard.trends import (
    OPEN_TYPE,
    modal_action,
    register_trend_callbacks,
    trend_panel,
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
    return f"{value:.{decimals}f}"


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

TRENDS_HINT = "View trends →"


def trend_card(children, metric):
    """A card that opens the pop-up trend panel for `metric` when clicked.

    Keyboard: it takes focus with Tab, and Enter or Space opens it
    (assets/modal.js turns those keys into a click)."""
    return html.Div(
        children,
        id={"type": OPEN_TYPE, "metric": metric},
        n_clicks=0,
        role="button",
        tabIndex=0,
        className="card glass trend-card",
        **{"aria-haspopup": "dialog"},
    )


def card_cap(icon_name, text, trends=False):
    """A card's title; with trends=True, a "View trends" hint on the right.

    The hint is plain text: the whole card opens the trend panel."""
    cap = html.Span([icon(icon_name, CAP_ICON), text], className="cap")
    if not trends:
        return cap
    return html.Div([cap, html.Span(TRENDS_HINT, className="card-more")], className="card-head")


MODAL_PREFIX = "modal"


layout = html.Div(
    [
        dcc.Interval(id="now-interval", interval=120_000),
        # The sun/moon icon beside the temperature (see sky_icon.py).
        dcc.Store(id="sky-icon-data"),

        html.Div(
            [
                html.Section(id="now-hero", className="hero"),

                html.Section(
                    [
                        html.Div(
                            [
                                card_cap("clock", "Last 24 hours"),
                                html.Button(TRENDS_HINT, id={"type": OPEN_TYPE, "metric": "temperature"}, n_clicks=0, className="link-button", title="Temperature trends", **{"aria-haspopup": "dialog"}),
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
            ],
            className="now-top",
        ),

        html.Div(id="now-cards", className="cards"),

        # Pop-up trend panel: opens over the page when a card is clicked.
        html.Div(
            [
                html.Div(id="modal-backdrop", className="modal-backdrop", n_clicks=0),
                html.Div(
                    [
                        html.Button("✕", id="modal-close", className="modal-close", n_clicks=0, title="Close (Esc)", **{"aria-label": "Close"}),
                        *trend_panel(MODAL_PREFIX, title_class="title modal-title"),
                    ],
                    className="modal-panel",
                    role="dialog",
                    **{"aria-modal": "true", "aria-labelledby": f"{MODAL_PREFIX}-title"},
                ),
            ],
            id="trend-modal",
            className="modal",
        ),
    ],
    className="now-page",
)


# ---------------------------------------------------------
# Pieces
# ---------------------------------------------------------

def hero_row(temp_display):
    """The temperature with the sun/moon icon on its right. The icon's
    picture is filled in by the two callbacks at the end of this file."""
    return html.Div(
        [
            html.H1(temp_display, className="hero-temp"),
            html.Img(id="sky-icon", className="sky-icon is-hidden", alt=""),
        ],
        className="hero-row",
    )


def build_hero(station, record, history):
    location = html.Div([icon("pin", "rgba(226,232,255,0.85)"), f"{STATION_LABELS.get(station, station)} station"], className="hero-loc")

    if not record:
        return [
            location,
            hero_row(DASH),
            html.Div("Waiting for the latest reading", className="hero-sub"),
        ]

    temperature = record.get("temperature")
    if is_number(temperature):
        temp_display = [f"{temperature:.1f}", html.Span("°", className="hero-deg")]
    else:
        temp_display = DASH

    observed = parse_dt(record.get("dt"))
    # Humidity and wind have their own cards, so the line under the
    # temperature is just the time of day.
    parts = [part_of_day(observed) if observed else None]

    children = [
        location,
        hero_row(temp_display),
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


def strip(history, column, how="mean", slots=48, low=None, high=None, label=None):
    """
    A row of thin bars showing `column` over the last 24 hours, newest on
    the right and a little brighter. Empty when there is no history.
    """
    if history.empty or column not in history.columns:
        return html.Div(className="strip", **{"aria-hidden": "true"})
    end = history["bucket_ts"].max()
    values = strip_values(history["bucket_ts"], history[column], end, slots=slots, how=how)
    heights = strip_heights(values, low=low, high=high)
    def bar_class(index, value):
        if value is None:
            return "sbar gap"
        if how == "sum" and value == 0:
            return "sbar dry"  # a dry hour: a faint stub on the baseline
        return "sbar now" if index == len(values) - 1 else "sbar"

    bars = [
        html.Span(className=bar_class(index, value), style={"height": f"{height * 100:.0f}%"})
        for index, (value, height) in enumerate(zip(values, heights))
    ]
    extra = {"role": "img", "aria-label": label} if label else {"aria-hidden": "true"}
    return html.Div(bars, className="strip", **extra)


def peak_text(history, column, unit):
    if history.empty or column not in history.columns or history[column].notna().sum() == 0:
        return None
    row = history.loc[history[column].idxmax()]
    return f"peaked {row[column]:.1f}{unit} at {clock(row['bucket_ts'])}"


def note_row(left, right=None):
    """A card's bottom note: one part on the left, one on the right."""
    return html.Div(
        [html.Span(left, className="note"), html.Span(right or "", className="note")],
        className="note-row",
    )


def wind_speed_card(record, history):
    speed = record.get("wind_speed") if record else None
    calm = ws.is_calm(speed)
    share = min(max(speed or 0, 0) / WIND_SCALE_MAX_MPH, 1) * 100 if is_number(speed) else 0

    note = ws.wind_description(speed)
    peak = peak_text(history, "wind_speed", " mph")
    peak_note = f"Peak {peak.removeprefix('peaked ')}" if peak else None

    return trend_card(
        [
            card_cap("wind", "Wind speed", trends=True),
            html.Div(
                ["Calm"] if calm else [fmt(speed), html.Span(" mph", className="unit")],
                className="big",
            ),
            strip(history, "wind_speed", low=0, label="Wind speed over the last 24 hours"),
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
            note_row(note, peak_note),
        ],
        "wind_speed",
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
            # The arrow starts at the centre hub and points to where the
            # wind comes from, matching the "WNW · from the west" text.
            html.Div(className="needle", style={"transform": f"rotate({rotation}deg)"}),
            html.Span(className="hub"),
        ],
        className="compass calm" if calm else "compass",
        role="img",
        **{"aria-label": "Wind is calm" if calm else f"Wind from {degrees:.0f} degrees"},
    )

    # Not clickable: the API keeps no wind-direction history to chart.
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
    temperature = record.get("temperature") if record else None
    change = change_over(history, "humidity")

    if change is None:
        note = "Relative humidity"
    elif abs(change) < 2:
        note = "Steady over 3 h"
    else:
        note = f"{'Up' if change > 0 else 'Down'} {abs(change):.0f} points in 3 h"
    dew = dew_point_f(temperature, humidity) if is_number(temperature) and is_number(humidity) else None
    dew_note = f"Dew point {dew:.0f}°" if dew is not None else None

    present = history["humidity"].dropna() if not history.empty and "humidity" in history.columns else []
    low = max(0.0, float(min(present)) - 10) if len(present) else None

    return trend_card(
        [
            card_cap("drop", "Humidity", trends=True),
            html.Div([fmt(humidity, 0), html.Span("%", className="unit")], className="big"),
            strip(history, "humidity", low=low, label="Humidity over the last 24 hours"),
            html.Div(
                html.Div(className="bar-fill", style={"width": f"{min(max(humidity or 0, 0), 100):.0f}%"}),
                className="bar",
            ),
            note_row(note, dew_note),
        ],
        "humidity",
    )


def pressure_card(record, history):
    pressure = record.get("pressure") if record else None
    change = change_over(history, "pressure")

    if change is None:
        trend = "Pressure"
    elif abs(change) < 0.5:
        trend = "Steady"
    elif abs(change) < 2:
        trend = f"{'Rising' if change > 0 else 'Falling'} slowly"
    else:
        trend = "Rising" if change > 0 else "Falling"

    range_note = None
    if not history.empty and "pressure" in history.columns and history["pressure"].notna().any():
        range_note = f"24 h range {history['pressure'].min():.0f}–{history['pressure'].max():.0f}"

    if is_number(pressure):
        clamped = min(max(pressure, PRESSURE_MIN_HPA), PRESSURE_MAX_HPA)
        middle = (PRESSURE_MIN_HPA + PRESSURE_MAX_HPA) / 2
        angle = (clamped - middle) / (PRESSURE_MAX_HPA - middle) * 90
    else:
        angle = 0

    return trend_card(
        [
            card_cap("gauge", "Pressure", trends=True),
            html.Div(
                [
                    html.Div([fmt(pressure, 0), html.Span(" hPa", className="unit")], className="big"),
                    html.Div(
                        [
                            html.Span(str(PRESSURE_MIN_HPA), className="gauge-end"),
                            html.Div(html.Div(className="gauge-needle", style={"transform": f"rotate({angle:.0f}deg)"}), className="gauge"),
                            html.Span(str(PRESSURE_MAX_HPA), className="gauge-end"),
                        ],
                        className="gauge-box",
                        role="img",
                        **{"aria-label": f"Pressure gauge from {PRESSURE_MIN_HPA} to {PRESSURE_MAX_HPA} hectopascals"},
                    ),
                ],
                className="press-top",
            ),
            strip(history, "pressure", label="Pressure over the last 24 hours"),
            note_row(trend, range_note),
        ],
        "pressure",
    )


def rainfall_card(history):
    total, note = None, "No rain data"
    labels = []

    if not history.empty and "rainfall" in history.columns:
        rain = history.dropna(subset=["rainfall"])
        total = float(rain["rainfall"].sum())
        last = history["bucket_ts"].max()

        wet = rain[rain["rainfall"] > 0]
        if wet.empty:
            note = "Dry for the last 24 h"
        elif wet["bucket_ts"].max() >= last - timedelta(minutes=10):
            note = "Raining now"
        else:
            note = f"Last 24 h · dry since {clock(wet['bucket_ts'].max())}"

        labels = [hour_label(last - timedelta(hours=hours)) for hours in (24, 18, 12, 6)] + ["Now"]

    bars = strip(history, "rainfall", how="sum", slots=24, low=0, label="Rain per hour over the last 24 hours")
    bars.className = "strip strip-rain"

    return trend_card(
        [
            card_cap("rain", "Rainfall", trends=True),
            html.Div([fmt(total, 2), html.Span(" in", className="unit")], className="big"),
            bars,
            html.Div([html.Span(text) for text in labels], className="strip-labels"),
            html.Div(note, className="note"),
        ],
        "rainfall",
    )


# Sun-arc geometry, in % of the .sunpath box (see style.css): the arc's
# centre sits on the horizon at 80% down, 45% wide and 70% tall.
SUN_ARC_CENTER_X = 50
SUN_ARC_RADIUS_X = 45
SUN_ARC_HORIZON_Y = 80
SUN_ARC_RADIUS_Y = 70
SUN_BELOW_Y = 90


def sun_position(sun):
    """Position of the sun dot in %: (left, top, below the horizon)."""
    if sun is None:
        return None
    if sun["phase"] == "evening":
        return SUN_ARC_CENTER_X + SUN_ARC_RADIUS_X - 3, SUN_BELOW_Y, True
    if sun["phase"] == "night":
        return SUN_ARC_CENTER_X - SUN_ARC_RADIUS_X + 3, SUN_BELOW_Y, True
    length = (sun["sunset"] - sun["sunrise"]).total_seconds()
    progress = (sun["now"] - sun["sunrise"]).total_seconds() / length if length > 0 else 0.5
    angle = math.pi * min(1.0, max(0.0, progress))
    return (
        SUN_ARC_CENTER_X - SUN_ARC_RADIUS_X * math.cos(angle),
        SUN_ARC_HORIZON_Y - SUN_ARC_RADIUS_Y * math.sin(angle),
        False,
    )


def sun_notes(sun):
    """The (left, right) notes under the sun arc; either side may be empty."""
    if sun is None:
        return ["Light level", ""]
    daylight = duration_text(sun["sunset"] - sun["sunrise"])
    if sun["phase"] == "day":
        return [f"~{daylight} of daylight", f"Sets in {duration_text(sun['sunset'] - sun['now'])}"]
    if sun["phase"] == "evening":
        return [f"{daylight} of daylight", "Sun has set"]
    return ["", f"Sunrise in {duration_text(sun['sunrise'] - sun['now'])}"]


def sun_time_label(when, estimated):
    return ("~" if estimated else "") + clock(when)


def light_card(record, history):
    lux = record.get("lux") if record else None

    sun = None
    if not history.empty and "lux" in history.columns and history["lux"].notna().any():
        sun = sun_day(history["bucket_ts"], history["lux"], ws.TWILIGHT_LUX)

    position = sun_position(sun)
    arc_children = [html.Div(className="arc"), html.Div(className="horizon")]
    if position is not None:
        left, top, below = position
        arc_children.append(
            html.Div(className="sun down" if below else "sun", style={"left": f"{left:.1f}%", "top": f"{top:.1f}%"})
        )

    if sun is None:
        rise_text = set_text = DASH
        rise_title = set_title = "Not enough light readings yet"
    else:
        rise_text = sun_time_label(sun["sunrise"], sun["sunrise_estimated"])
        set_text = sun_time_label(sun["sunset"], sun["sunset_estimated"])
        rise_title = "Expected sunrise, from yesterday's" if sun["sunrise_estimated"] else "Sunrise, measured by the light sensor"
        set_title = "Expected sunset, from yesterday's" if sun["sunset_estimated"] else "Sunset, measured by the light sensor"

    left, right = sun_notes(sun)
    notes = [html.Span(left, className="note"), html.Span(right, className="note")]

    return trend_card(
        [
            card_cap("sun", "Light", trends=True),
            html.Div([thousands(lux) if is_number(lux) else DASH, html.Span(" lx", className="unit")], className="big"),
            html.Div(
                [
                    html.Div(arc_children, className="sunpath", **{"aria-hidden": "true"}),
                    html.Div(
                        [
                            html.Span(rise_text, title=rise_title),
                            html.Span(set_text, title=set_title),
                        ],
                        className="sun-times",
                        **{"aria-label": f"Sunrise {rise_text}, sunset {set_text}"},
                    ),
                ],
                className="sunbox",
            ),
            html.Div(notes, className="light-notes"),
        ],
        "lux",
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
        wind_speed_card(record, history),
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


@callback(
    Output(f"{MODAL_PREFIX}-metric", "data"),
    Output("trend-modal", "className"),
    Input({"type": OPEN_TYPE, "metric": ALL}, "n_clicks"),
    Input("modal-close", "n_clicks"),
    Input("modal-backdrop", "n_clicks"),
    prevent_initial_call=True,
)
def toggle_modal(_opens, _close, _backdrop):
    value = ctx.triggered[0]["value"] if ctx.triggered else None
    return modal_action(ctx.triggered_id, value)


register_trend_callbacks(MODAL_PREFIX)


@callback(
    Output("sky-icon-data", "data"),
    Input("app-root", "className"),
)
def update_sky_icon(class_name):
    """The icon picked in app.update_scene (an "icon-..." class), drawn
    as an image; the moon in its phase right now."""
    key = sky_icon.key_from_class(class_name)
    if key is None:
        return None
    phase = sky_icon.moon_phase(datetime.now(timezone.utc))
    return {"src": sky_icon.icon_src(key, phase), "alt": sky_icon.icon_label(key, phase)}


# In the browser, so the icon reappears at once when the temperature
# block is redrawn every two minutes, with no round trip to the server.
clientside_callback(
    """
    function (data, _hero) {
        if (!data || !data.src) { return ["", "", "sky-icon is-hidden"]; }
        return [data.src, data.alt, "sky-icon"];
    }
    """,
    Output("sky-icon", "src"),
    Output("sky-icon", "alt"),
    Output("sky-icon", "className"),
    Input("sky-icon-data", "data"),
    Input("now-hero", "children"),
)
