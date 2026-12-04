"""
The trend panel: chart, stats and table for one weather metric.

Used twice: as the /trends/<metric> page, and as the pop-up panel that
opens over the Now page when a card is clicked. Each use gets its own
id prefix ("trend", "modal") and its own set of callbacks, registered
with register_trend_callbacks(prefix).
"""

import httpx
import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, State, callback, ctx, dcc, html, no_update

from weather_platform.dashboard.common import (
    STATION_COLORS,
    STATION_LABELS,
    TABLE_PAGE_SIZE,
    difference_header,
    fetch_history,
    paginate,
    signed_difference,
    signed_thousands,
    station_label,
    thousands,
    thousands_ticks,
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
    if metric == "lux":
        return f"{thousands(value)}{config['short']}"
    return f"{value:.{config['decimals']}f}{config['short']}"


def hover_texts(values):
    """Light readings as hover text, e.g. ['450', '12.3K'] (blank when missing)."""
    return ["" if pd.isna(v) else thousands(v) for v in values]


def time_text(timestamp, window=None):
    """When a high or low happened, with just enough date to be clear.

    24 h and 7 d: weekday ("Fri 3:05 PM"). 30 d: month and day, since a
    weekday repeats ("Nov 13, 3:05 PM"). 1 y: with the year, since the
    months of two years overlap ("Dec 10, 2025, 3:05 PM").
    """
    clock = timestamp.strftime("%-I:%M %p")
    if window == "month":
        return f"{timestamp:%b} {timestamp.day}, {clock}"
    if window == "year":
        return f"{timestamp:%b} {timestamp.day}, {timestamp.year}, {clock}"
    return f"{timestamp:%a} {clock}"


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


# Windows whose chart shows one point per day instead of every bucket:
# a year of hourly points is too dense to read on one screen.
DAILY_CHART_WINDOWS = ("year",)


def daily_frame(frame, metric):
    """
    Buckets rolled up to one row per station per day.

    Columns: station, bucket_ts (start of the day), the metric (the day's
    average, or its total for rainfall) and, except for rainfall, low and
    high (the day's lowest and highest bucket).
    """
    valid = frame.dropna(subset=[metric]).assign(day=lambda f: f["bucket_ts"].dt.floor("D"))
    grouped = valid.groupby(["station", "day"], sort=False)[metric]
    if METRIC_CONFIG[metric].get("total"):
        daily = grouped.sum().rename(metric).reset_index()
    else:
        daily = grouped.agg(["mean", "min", "max"]).reset_index().rename(
            columns={"mean": metric, "min": "low", "max": "high"}
        )
    return daily.rename(columns={"day": "bucket_ts"}).sort_values(["station", "bucket_ts"]).reset_index(drop=True)


def add_daily_traces(figure, daily, metric):
    """Daily averages as lines over a faint low-to-high band (rain: daily-total bars)."""
    config = METRIC_CONFIG[metric]
    places = config["decimals"]
    for station, rows in daily.groupby("station", sort=False):
        color = STATION_COLORS.get(station, "#A5B4FC")
        name = station_label(station)

        if metric == "rainfall":
            figure.add_trace(go.Bar(
                x=rows["bucket_ts"], y=rows[metric], name=name,
                marker={"color": color, "line": {"width": 0}}, opacity=0.9,
                hovertemplate=f"{name}: <b>%{{y:.{places}f}} {config['unit']}</b> that day<extra></extra>",
            ))
            continue

        figure.add_trace(go.Scatter(
            x=rows["bucket_ts"], y=rows["low"], mode="lines", line={"width": 0},
            showlegend=False, hoverinfo="skip",
        ))
        figure.add_trace(go.Scatter(
            x=rows["bucket_ts"], y=rows["high"], mode="lines", line={"width": 0},
            fill="tonexty", fillcolor=hex_to_rgba(color, 0.16),
            showlegend=False, hoverinfo="skip",
        ))
        figure.add_trace(go.Scatter(
            x=rows["bucket_ts"], y=rows[metric], name=name, mode="lines",
            line={"color": color, "width": 2, "shape": "spline", "smoothing": 0.4},
            customdata=(
                list(zip(hover_texts(rows[metric]), hover_texts(rows["low"]), hover_texts(rows["high"])))
                if metric == "lux"
                else rows[["low", "high"]].to_numpy()
            ),
            hovertemplate=(
                f"{name}: <b>%{{customdata[0]}} {config['unit']}</b> average"
                f" · %{{customdata[1]}}–%{{customdata[2]}}<extra></extra>"
                if metric == "lux"
                else
                f"{name}: <b>%{{y:.{places}f}} {config['unit']}</b> average"
                f" · %{{customdata[0]:.{places}f}}–%{{customdata[1]:.{places}f}}<extra></extra>"
            ),
        ))


def hex_to_rgba(color, alpha):
    """#RRGGBB as an rgba() string; other colour strings are returned as they are."""
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
        return f"rgba({red},{green},{blue},{alpha})"
    return color


def build_figure(frame, metric, window=None):
    config = METRIC_CONFIG[metric]
    figure = go.Figure()

    if window in DAILY_CHART_WINDOWS:
        daily = daily_frame(frame, metric)
        add_daily_traces(figure, daily, metric)
        if daily["station"].nunique() == 1 and not config.get("zero") and metric != "rainfall":
            low, high = daily["low"].min(), daily["high"].max()
            pad = max((high - low) * 0.05, 0.5)
            figure.update_yaxes(range=[low - pad, high + pad])
        return style_figure(figure, metric)

    for station, rows in frame.groupby("station", sort=False):
        color = STATION_COLORS.get(station, "#A5B4FC")
        name = station_label(station)
        hover = f"{name}: <b>%{{y:.{config['decimals']}f}} {config['unit']}</b><extra></extra>"

        if metric == "rainfall":
            figure.add_trace(go.Bar(
                x=rows["bucket_ts"], y=rows[metric], name=name,
                marker={"color": color, "line": {"width": 0}}, opacity=0.9,
                hovertemplate=hover,
            ))
        elif metric == "lux":
            figure.add_trace(go.Scatter(
                x=rows["bucket_ts"], y=rows[metric], name=name, mode="lines",
                line={"color": color, "width": 2.5, "shape": "spline", "smoothing": 0.4},
                customdata=hover_texts(rows[metric]),
                hovertemplate=f"{name}: <b>%{{customdata}} {config['unit']}</b><extra></extra>",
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

    return style_figure(figure, metric)


def style_figure(figure, metric):
    """The shared look: transparent background, axes, hover label."""
    config = METRIC_CONFIG[metric]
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
        # One number format for every tick: no thousands commas, no trailing
        # zeros ("1017" and "1016.5").
        tickformat="~f",
        ticksuffix=config["short"] if metric in ("temperature", "humidity") else "",
        rangemode="tozero" if config.get("zero") else "normal",
    )
    if metric == "lux":
        # Light ticks read like the values: '500', '20K', '2.5K'.
        top = max(
            (float(pd.Series(trace.y).max()) for trace in figure.data
             if trace.y is not None and len(trace.y) and pd.Series(trace.y).notna().any()),
            default=0.0,
        )
        values, labels = thousands_ticks(top)
        figure.update_yaxes(tickmode="array", tickvals=values, ticktext=labels)
    return figure


def stat_box(label, value, sub=None, swatch=None):
    head = html.Div(label, className="stat-label")
    body = html.Div([value, html.Span(f" {sub}", className="stat-sub") if sub else None], className="stat-value")
    if swatch:
        return html.Div([html.Span(className="swatch", style={"background": swatch}), html.Div([head, body])], className="stat-row")
    return html.Div([head, body])


def build_stats(frame, metric, window=None):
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
        return place + time_text(row["bucket_ts"], window)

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


def table_data(frame, metric, window):
    """Every table row as plain text (JSON-safe, kept in a Store for paging)."""
    table = table_frame(frame, metric, window)
    if table.empty:
        return None

    config = METRIC_CONFIG[metric]
    stations = [s for s in STATION_LABELS if s in table.columns] + [s for s in table.columns if s not in STATION_LABELS]
    compare = len(stations) == 2
    time_format = WINDOW_CONFIG[window]["table_label"]

    rows = []
    for period, values in table.iterrows():
        row = {
            "time": period.strftime(time_format),
            "values": [value_text(metric, values.get(s)) for s in stations],
        }
        if compare:
            a, b = values.get(stations[0]), values.get(stations[1])
            if pd.isna(a) or pd.isna(b):
                row["diff"] = "—"
            elif metric == "lux":
                row["diff"] = signed_thousands(b - a, config["short"])
            else:
                row["diff"] = signed_difference(b - a, config["decimals"], config["short"])
        rows.append(row)

    return {
        "stations": stations,
        "diff_header": difference_header(stations[0], stations[1]) if compare else None,
        "rows": rows,
    }


def render_table(data, rows):
    header = [html.Th("Time")] + [
        html.Th([html.Span(className="swatch", style={"background": STATION_COLORS.get(s, "#A5B4FC"), "display": "inline-block", "verticalAlign": "middle", "marginRight": "8px", "width": "14px"}), station_label(s)])
        for s in data["stations"]
    ]
    if data["diff_header"]:
        header.append(html.Th(data["diff_header"]))

    body = []
    for row in rows:
        cells = [html.Td(row["time"])] + [html.Td(value) for value in row["values"]]
        if data["diff_header"]:
            cells.append(html.Td(row["diff"], className="muted"))
        body.append(html.Tr(cells))

    return html.Table([html.Thead(html.Tr(header)), html.Tbody(body)], className="data-table")


def load(metric, window, station):
    frame = fetch_history(window, station=station, metric=metric)
    if not frame.empty and metric in frame.columns:
        frame = frame.dropna(subset=[metric])
    return frame


def table_note(metric, window):
    note = {
        "day": "Every 3 hours shown · per-minute values in the download",
        "week": "Daily figures shown · 5-minute values in the download",
        "month": "Daily figures shown · 15-minute values in the download",
        "year": "Monthly figures shown · hourly values in the download",
    }[window]
    if METRIC_CONFIG[metric].get("total"):
        note = note.replace("figures", "totals")
    return note


def trend_content(metric, window, station):
    """
    Everything the panel shows for one selection:
    (figure, stats, eyebrow, table data, table note).
    """
    if metric not in METRIC_CONFIG or window not in WINDOW_CONFIG:
        return empty_figure("Unsupported selection."), [], "", None, ""

    window_config = WINDOW_CONFIG[window]
    who = "Both stations" if station == "all" else station_label(station)
    eyebrow = f"{who} · {window_config['label']}"
    detail = window_config["detail"]
    if window in DAILY_CHART_WINDOWS:
        detail = "daily totals" if METRIC_CONFIG[metric].get("total") else "daily average and range"

    try:
        frame = load(metric, window, station)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Unable to retrieve historical weather data: {exc}")
        return empty_figure("Couldn't reach the weather API. Try again in a minute."), [], eyebrow, None, ""

    if frame.empty:
        return empty_figure("No readings for this selection yet."), [], eyebrow, None, ""

    return (
        build_figure(frame, metric, window),
        build_stats(frame, metric, window),
        f"{eyebrow} · {detail}",
        table_data(frame, metric, window),
        table_note(metric, window),
    )


def csv_download(metric, window, station):
    """The selection's readings as a CSV download, or no_update."""
    if metric not in METRIC_CONFIG or window not in WINDOW_CONFIG:
        return no_update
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


# ---------------------------------------------------------
# Panel layout
# ---------------------------------------------------------

def panel_ids(prefix):
    """Every component id the panel uses, for one prefix."""
    names = (
        "metric", "table-data", "table-page", "download", "eyebrow", "title",
        "station", "window", "stats", "view", "chart", "chart-area",
        "table", "table-note", "table-prev", "table-page-label",
        "table-next", "csv", "table-panel",
    )
    return {name: f"{prefix}-{name}" for name in names}


def trend_panel(prefix, metric=None, chips=None, title_class="title"):
    """
    The panel's components: [stores, header, optional chips, chart card].

    `metric` seeds the metric store (the Trends page); leave it None when
    a callback sets it (the pop-up). `chips` is an optional row placed
    between the header and the chart card.
    """
    ids = panel_ids(prefix)
    title = METRIC_CONFIG[metric]["label"] if metric in METRIC_CONFIG else ""

    parts = [
        dcc.Store(id=ids["metric"], data=metric),
        dcc.Store(id=ids["table-data"]),
        dcc.Store(id=ids["table-page"], data=1),
        dcc.Download(id=ids["download"]),

        html.Section(
            [
                html.Div(
                    [
                        html.Div(id=ids["eyebrow"], className="eyebrow"),
                        html.H1(title, id=ids["title"], className=title_class),
                    ]
                ),
                html.Div(
                    [
                        dcc.RadioItems(
                            id=ids["station"],
                            options=STATION_OPTIONS,
                            value="all",
                            className="seg glass",
                            persistence=True,
                            persistence_type="session",
                        ),
                        dcc.RadioItems(
                            id=ids["window"],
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
    ]

    if chips is not None:
        parts.append(chips)

    parts.append(
        html.Section(
            [
                html.Div(id=ids["stats"], className="stats"),
                dcc.RadioItems(
                    id=ids["view"],
                    options=[
                        {"label": "Chart", "value": "chart"},
                        {"label": "Table", "value": "table"},
                    ],
                    value="chart",
                    className="seg glass view-switch",
                    persistence=True,
                    persistence_type="session",
                ),
                html.Div(
                    dcc.Loading(
                        dcc.Graph(
                            id=ids["chart"],
                            config={
                                "displaylogo": False,
                                "scrollZoom": False,
                                "responsive": True,
                                "modeBarButtonsToRemove": ["lasso2d", "select2d", "autoScale2d"],
                            },
                            style={"height": "100%"},
                        ),
                        type="dot",
                        color="rgba(255,255,255,0.8)",
                        delay_show=400,
                        parent_className="chart-loading",
                    ),
                    id=ids["chart-area"],
                    className="chart-area",
                ),
                html.Div(
                    [
                        html.Div(id=ids["table"], className="table-wrap"),
                        html.Div(
                            [
                                html.Span(id=ids["table-note"], className="table-note"),
                                html.Div(
                                    [
                                        html.Button("‹ Prev", id=ids["table-prev"], className="btn-page", n_clicks=0),
                                        html.Span(id=ids["table-page-label"], className="page-label"),
                                        html.Button("Next ›", id=ids["table-next"], className="btn-page", n_clicks=0),
                                    ],
                                    className="pager",
                                    **{"aria-label": "Table pages"},
                                ),
                                html.Button("Download CSV ↓", id=ids["csv"], className="btn-link", n_clicks=0),
                            ],
                            className="table-foot",
                        ),
                    ],
                    id=ids["table-panel"],
                    className="table-panel",
                    style={"display": "none"},
                ),
            ],
            className="chart-card glass",
        )
    )
    return parts


# ---------------------------------------------------------
# Callbacks
# ---------------------------------------------------------

def register_trend_callbacks(prefix):
    """Wire up one panel's chart, table, paging and download."""
    ids = panel_ids(prefix)

    @callback(
        Output(ids["chart"], "figure"),
        Output(ids["stats"], "children"),
        Output(ids["eyebrow"], "children"),
        Output(ids["table-data"], "data"),
        Output(ids["table-note"], "children"),
        Output(ids["title"], "children"),
        Input(ids["station"], "value"),
        Input(ids["window"], "value"),
        Input(ids["metric"], "data"),
    )
    def update_trend(station, window, metric):
        if metric is None:
            # The pop-up before any card is clicked: nothing to fetch.
            return no_update, no_update, no_update, no_update, no_update, no_update
        title = METRIC_CONFIG[metric]["label"] if metric in METRIC_CONFIG else ""
        return (*trend_content(metric, window, station), title)

    @callback(
        Output(ids["chart-area"], "style"),
        Output(ids["table-panel"], "style"),
        Input(ids["view"], "value"),
    )
    def show_view(view):
        """Chart or table, one at a time, in the same space."""
        hidden = {"display": "none"}
        return (hidden, {}) if view == "table" else ({}, hidden)

    @callback(
        Output(ids["table"], "children"),
        Output(ids["table-page"], "data"),
        Output(ids["table-page-label"], "children"),
        Output(ids["table-prev"], "disabled"),
        Output(ids["table-next"], "disabled"),
        Input(ids["table-data"], "data"),
        Input(ids["table-prev"], "n_clicks"),
        Input(ids["table-next"], "n_clicks"),
        State(ids["table-page"], "data"),
    )
    def show_table_page(data, _prev, _next, page):
        """Ten rows at a time; back to page 1 whenever the selection changes."""
        if not data or not data.get("rows"):
            return html.P("No readings for this selection.", className="note"), 1, "", True, True

        if ctx.triggered_id == ids["table-prev"]:
            page = (page or 1) - 1
        elif ctx.triggered_id == ids["table-next"]:
            page = (page or 1) + 1
        else:
            page = 1

        rows, page, page_count = paginate(data["rows"], page, TABLE_PAGE_SIZE)
        return (
            render_table(data, rows),
            page,
            f"Page {page} of {page_count}",
            page <= 1,
            page >= page_count,
        )

    @callback(
        Output(ids["download"], "data"),
        Input(ids["csv"], "n_clicks"),
        State(ids["station"], "value"),
        State(ids["window"], "value"),
        State(ids["metric"], "data"),
        prevent_initial_call=True,
    )
    def download_csv(_, station, window, metric):
        return csv_download(metric, window, station)


# ---------------------------------------------------------
# Pop-up panel: open and close
# ---------------------------------------------------------

OPEN_TYPE = "trend-open"
CLOSE_IDS = ("modal-close", "modal-backdrop")


def modal_action(triggered_id, value):
    """
    What a click does to the pop-up: (metric to show, panel class).

    A card click opens the panel on that card's metric; the close button
    or a click on the blurred background closes it. Cards are redrawn
    every refresh with n_clicks back at 0, which is not a click, so a
    zero or missing value changes nothing.
    """
    if not value:
        return no_update, no_update
    if isinstance(triggered_id, dict) and triggered_id.get("type") == OPEN_TYPE:
        metric = triggered_id.get("metric")
        if metric in METRIC_CONFIG:
            return metric, "modal open"
        return no_update, no_update
    if triggered_id in CLOSE_IDS:
        return no_update, "modal"
    return no_update, no_update
