import httpx
import pandas as pd
import plotly.graph_objects as go
from dash import (
    Input,
    Output,
    State,
    callback,
    dcc,
    html,
    no_update,
    register_page,
)

from weather_platform.dashboard.common import (
    STATION_COLORS,
    STATION_LABELS,
    fetch_history,
    icon,
    station_label,
)


register_page(
    __name__,
    path_template="/trends/<metric>",
    title="Weather Analytics · Trends",
)


# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

METRIC_CONFIG = {
    "temperature": {"label": "Temperature", "chip": "Temperature", "unit": "°F", "short": "°", "decimals": 1},
    "wind_speed": {"label": "Wind speed", "chip": "Wind", "unit": "mph", "short": " mph", "decimals": 1, "zero": True},
    "humidity": {"label": "Humidity", "chip": "Humidity", "unit": "%", "short": "%", "decimals": 1, "zero": True},
    "pressure": {"label": "Pressure", "chip": "Pressure", "unit": "hPa", "short": " hPa", "decimals": 1},
    "rainfall": {"label": "Rainfall", "chip": "Rainfall", "unit": "in", "short": " in", "decimals": 2, "zero": True, "total": True},
    "lux": {"label": "Light", "chip": "Light", "unit": "lx", "short": " lx", "decimals": 0, "zero": True},
}

WINDOW_CONFIG = {
    "day": {"button": "24 h", "label": "last 24 hours", "table_every": "3h", "table_label": "%a %-I %p", "detail": "one-minute averages"},
    "week": {"button": "7 d", "label": "last 7 days", "table_every": "D", "table_label": "%a, %b %-d", "detail": "five-minute averages"},
    "month": {"button": "30 d", "label": "last 30 days", "table_every": "D", "table_label": "%a, %b %-d", "detail": "fifteen-minute averages"},
    "year": {"button": "1 y", "label": "last 12 months", "table_every": "MS", "table_label": "%b %Y", "detail": "hourly averages"},
}

STATION_OPTIONS = [{"label": "All stations", "value": "all"}] + [
    {"label": label, "value": value} for value, label in STATION_LABELS.items()
]


def value_text(metric, value):
    config = METRIC_CONFIG[metric]
    if value is None or pd.isna(value):
        return "—"
    return f"{value:,.{config['decimals']}f}{config['short']}"


def time_text(timestamp):
    return timestamp.strftime("%a %-I:%M %p")


# ---------------------------------------------------------
# Layout
# ---------------------------------------------------------

def not_found(metric):
    message = (
        "Wind direction isn't charted: the API keeps no direction history."
        if metric == "wind_direction"
        else "That weather metric isn't supported."
    )
    return html.Div(
        [
            html.H1("Nothing to chart here"),
            html.P(message),
            dcc.Link("← Back to current conditions", href="/"),
        ],
        className="empty",
    )


def layout(metric=None, **kwargs):
    if metric not in METRIC_CONFIG:
        return not_found(metric)

    config = METRIC_CONFIG[metric]

    return html.Div(
        [
            dcc.Store(id="trend-metric", data=metric),
            dcc.Store(id="table-open", data=True, storage_type="session"),
            dcc.Download(id="trend-download"),

            html.Section(
                [
                    html.Div(
                        [
                            html.Div(id="trend-eyebrow", className="eyebrow"),
                            html.H1(config["label"], className="title"),
                        ]
                    ),
                    html.Div(
                        [
                            dcc.RadioItems(
                                id="trend-station",
                                options=STATION_OPTIONS,
                                value="all",
                                className="seg glass",
                                persistence=True,
                                persistence_type="session",
                            ),
                            dcc.RadioItems(
                                id="trend-window",
                                options=[
                                    {"label": window["button"], "value": key}
                                    for key, window in WINDOW_CONFIG.items()
                                ],
                                value="day",
                                className="seg glass",
                                persistence=True,
                                persistence_type="session",
                            ),
                        ],
                        className="controls",
                    ),
                ],
                className="trend-head",
            ),

            html.Nav(
                [
                    dcc.Link(
                        other["chip"],
                        href=f"/trends/{key}",
                        className="chip active" if key == metric else "chip",
                    )
                    for key, other in METRIC_CONFIG.items()
                ],
                className="chips",
                **{"aria-label": "Metric"},
            ),

            html.Section(
                [
                    html.Div(id="trend-stats", className="stats"),
                    dcc.Loading(
                        dcc.Graph(
                            id="trend-chart",
                            config={
                                "displaylogo": False,
                                "scrollZoom": False,
                                "modeBarButtonsToRemove": ["lasso2d", "select2d", "autoScale2d"],
                            },
                            style={"height": "560px", "marginTop": "8px"},
                        ),
                        type="dot",
                        color="rgba(255,255,255,0.8)",
                        delay_show=400,
                    ),
                    html.Div(
                        html.Button(
                            [icon("table"), html.Span(id="table-toggle-label")],
                            id="table-toggle",
                            className="btn-ghost",
                            n_clicks=0,
                        ),
                        className="table-bar",
                    ),
                    html.Div(
                        [
                            html.Div(id="trend-table", className="table-wrap"),
                            html.Div(
                                [
                                    html.Span(id="trend-table-note"),
                                    html.Button("Download CSV ↓", id="trend-csv", className="btn-link", n_clicks=0),
                                ],
                                className="table-foot",
                            ),
                        ],
                        id="trend-table-panel",
                    ),
                ],
                className="chart-card glass",
            ),
        ]
    )


# ---------------------------------------------------------
# Figure, stats and table builders
# ---------------------------------------------------------

def empty_figure(message):
    figure = go.Figure()
    figure.add_annotation(
        text=message, x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False,
        font={"size": 16, "color": "rgba(226,232,255,0.75)", "family": "Inter"},
    )
    figure.update_layout(
        xaxis={"visible": False}, yaxis={"visible": False},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        margin={"l": 10, "r": 10, "t": 10, "b": 10},
    )
    return figure


def build_figure(frame, metric):
    config = METRIC_CONFIG[metric]
    figure = go.Figure()

    for station, rows in frame.groupby("station", sort=False):
        color = STATION_COLORS.get(station, "#A5B4FC")
        name = station_label(station)
        hover = f"{name}: <b>%{{y:,.{config['decimals']}f}} {config['unit']}</b><extra></extra>"

        if metric == "rainfall":
            figure.add_trace(go.Bar(
                x=rows["bucket_ts"], y=rows[metric], name=name,
                marker={"color": color, "line": {"width": 0}}, opacity=0.9,
                hovertemplate=hover,
            ))
        else:
            figure.add_trace(go.Scatter(
                x=rows["bucket_ts"], y=rows[metric], name=name, mode="lines",
                line={"color": color, "width": 2.5, "shape": "spline", "smoothing": 0.4},
                hovertemplate=hover,
            ))

    # A soft fill under the line when one station is shown.
    if len(figure.data) == 1 and metric != "rainfall":
        figure.data[0].update(
            fill="tozeroy",
            fillgradient={
                "type": "vertical",
                "colorscale": [[0, "rgba(255,255,255,0)"], [1, "rgba(255,255,255,0.16)"]],
            },
        )
        if not config.get("zero"):
            low, high = frame[metric].min(), frame[metric].max()
            pad = max((high - low) * 0.1, 0.5)
            figure.update_yaxes(range=[low - pad, high + pad])

    axis_font = {"family": "Inter", "size": 13, "color": "rgba(226,232,255,0.72)"}
    figure.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=axis_font,
        margin={"l": 56, "r": 16, "t": 16, "b": 40},
        hovermode="x unified",
        hoverlabel={
            "bgcolor": "rgba(255,255,255,0.96)",
            "bordercolor": "rgba(0,0,0,0)",
            "font": {"family": "Inter", "size": 13, "color": "#0B1430"},
        },
        showlegend=False,
        barmode="group",
        bargap=0.15,
        dragmode="zoom",
    )
    figure.update_xaxes(
        showgrid=False, zeroline=False, showline=True,
        linecolor="rgba(255,255,255,0.22)", ticks="", tickfont=axis_font,
        showspikes=True, spikemode="across", spikethickness=1,
        spikecolor="rgba(255,255,255,0.35)", spikedash="solid",
    )
    figure.update_yaxes(
        gridcolor="rgba(255,255,255,0.09)", zeroline=False, tickfont=axis_font,
        ticksuffix=config["short"] if metric in ("temperature", "humidity") else "",
        rangemode="tozero" if config.get("zero") else "normal",
    )
    return figure


def stat_box(label, value, sub=None, swatch=None):
    head = html.Div(label, className="stat-label")
    body = html.Div([value, html.Span(f" {sub}", className="stat-sub") if sub else None], className="stat-value")
    if swatch:
        return html.Div([html.Span(className="swatch", style={"background": swatch}), html.Div([head, body])], className="stat-row")
    return html.Div([head, body])


def build_stats(frame, metric):
    config = METRIC_CONFIG[metric]
    boxes = []

    for station, rows in frame.groupby("station", sort=False):
        rows = rows.dropna(subset=[metric])
        if rows.empty:
            continue
        if config.get("total"):
            value, label = rows[metric].sum(), f"{station_label(station)} · total"
        else:
            value, label = rows[metric].iloc[-1], station_label(station)
        boxes.append(stat_box(label, value_text(metric, value), swatch=STATION_COLORS.get(station)))

    valid = frame.dropna(subset=[metric])
    if valid.empty:
        return boxes

    several = valid["station"].nunique() > 1

    def where(row):
        place = f"{station_label(row['station'])}, " if several else ""
        return place + time_text(row["bucket_ts"])

    high = valid.loc[valid[metric].idxmax()]
    if config.get("total"):
        # Single readings are tiny; show one more decimal than the totals.
        boxes.append(stat_box("Wettest reading", f"{high[metric]:.3f}{config['short']}", where(high)))
    else:
        boxes.append(stat_box("High", value_text(metric, high[metric]), where(high)))

    if not config.get("total"):
        low = valid.loc[valid[metric].idxmin()]
        boxes.append(stat_box("Low", value_text(metric, low[metric]), where(low)))

    return boxes


def table_frame(frame, metric, window):
    """Readings grouped into table rows, one column per station, newest first."""
    config = METRIC_CONFIG[metric]
    every = WINDOW_CONFIG[window]["table_every"]

    table = (
        frame.dropna(subset=[metric])
        .assign(period=lambda f: f["bucket_ts"].dt.to_period("M").dt.start_time if every == "MS" else f["bucket_ts"].dt.floor(every))
        .pivot_table(index="period", columns="station", values=metric, aggfunc="sum" if config.get("total") else "mean")
        .sort_index(ascending=False)
    )
    return table


def build_table(frame, metric, window):
    table = table_frame(frame, metric, window)
    if table.empty:
        return html.P("No readings for this selection.", className="note")

    stations = [s for s in STATION_LABELS if s in table.columns] + [s for s in table.columns if s not in STATION_LABELS]
    compare = len(stations) == 2
    time_format = WINDOW_CONFIG[window]["table_label"]

    header = [html.Th("Time")] + [
        html.Th([html.Span(className="swatch", style={"background": STATION_COLORS.get(s, "#A5B4FC"), "display": "inline-block", "verticalAlign": "middle", "marginRight": "8px", "width": "14px"}), station_label(s)])
        for s in stations
    ]
    if compare:
        header.append(html.Th("Difference"))

    rows = []
    for period, values in table.iterrows():
        cells = [html.Td(period.strftime(time_format))]
        cells += [html.Td(value_text(metric, values.get(s))) for s in stations]
        if compare:
            a, b = values.get(stations[0]), values.get(stations[1])
            if pd.notna(a) and pd.notna(b):
                diff = b - a
                sign = "+" if diff >= 0 else "−"
                cells.append(html.Td(f"{sign}{value_text(metric, abs(diff))} {station_label(stations[1])}", className="muted"))
            else:
                cells.append(html.Td("—", className="muted"))
        rows.append(html.Tr(cells))

    return html.Table([html.Thead(html.Tr(header)), html.Tbody(rows)], className="data-table")


def load(metric, window, station):
    frame = fetch_history(window, station=station, metric=metric)
    if not frame.empty and metric in frame.columns:
        frame = frame.dropna(subset=[metric])
    return frame


# ---------------------------------------------------------
# Callbacks
# ---------------------------------------------------------

@callback(
    Output("trend-chart", "figure"),
    Output("trend-stats", "children"),
    Output("trend-eyebrow", "children"),
    Output("trend-table", "children"),
    Output("trend-table-note", "children"),
    Input("trend-station", "value"),
    Input("trend-window", "value"),
    Input("trend-metric", "data"),
)
def update_trend(station, window, metric):
    if metric not in METRIC_CONFIG or window not in WINDOW_CONFIG:
        return empty_figure("Unsupported selection."), [], "", None, ""

    window_config = WINDOW_CONFIG[window]
    who = "Both stations" if station == "all" else station_label(station)
    eyebrow = f"{who} · {window_config['label']}"
    note = {
        "day": "Every 3 hours shown · per-minute values in the download",
        "week": "Daily figures shown · 5-minute values in the download",
        "month": "Daily figures shown · 15-minute values in the download",
        "year": "Monthly figures shown · hourly values in the download",
    }[window]
    if METRIC_CONFIG[metric].get("total"):
        note = note.replace("figures", "totals")

    try:
        frame = load(metric, window, station)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Unable to retrieve historical weather data: {exc}")
        return empty_figure("Couldn't reach the weather API. Try again in a minute."), [], eyebrow, None, ""

    if frame.empty:
        return empty_figure("No readings for this selection yet."), [], eyebrow, None, ""

    return (
        build_figure(frame, metric),
        build_stats(frame, metric),
        f"{eyebrow} · {window_config['detail']}",
        build_table(frame, metric, window),
        note,
    )


@callback(
    Output("table-open", "data"),
    Input("table-toggle", "n_clicks"),
    State("table-open", "data"),
    prevent_initial_call=True,
)
def toggle_table(_, is_open):
    return not is_open


@callback(
    Output("trend-table-panel", "style"),
    Output("table-toggle-label", "children"),
    Output("table-toggle", "aria-expanded"),
    Input("table-open", "data"),
)
def show_table(is_open):
    is_open = is_open is not False
    return (
        {} if is_open else {"display": "none"},
        "Hide data table" if is_open else "Show data table",
        "true" if is_open else "false",
    )


@callback(
    Output("trend-download", "data"),
    Input("trend-csv", "n_clicks"),
    State("trend-station", "value"),
    State("trend-window", "value"),
    State("trend-metric", "data"),
    prevent_initial_call=True,
)
def download_csv(_, station, window, metric):
    try:
        frame = load(metric, window, station)
    except (httpx.HTTPError, ValueError):
        return no_update
    if frame.empty:
        return no_update

    unit = METRIC_CONFIG[metric]["unit"]
    wide = (
        frame.assign(station=frame["station"].map(station_label))
        .pivot_table(index="bucket_ts", columns="station", values=metric)
        .rename(columns=lambda name: f"{name} ({unit})")
        .reset_index()
        .rename(columns={"bucket_ts": "time"})
    )
    filename = f"{metric}_{window}_{station}.csv"
    return dcc.send_data_frame(wide.to_csv, filename, index=False)
