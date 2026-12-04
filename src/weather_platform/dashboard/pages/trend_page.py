from dash import dcc, html, register_page

from weather_platform.dashboard.trends import (
    METRIC_CONFIG,
    register_trend_callbacks,
    trend_panel,
)


register_page(
    __name__,
    path_template="/trends/<metric>",
    title="Weather Analytics · Trends",
)


# The chart, stats and table live in dashboard/trends.py, shared with
# the pop-up panel on the Now page.
PREFIX = "trend"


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


def metric_chips(metric):
    return html.Nav(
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
    )


def layout(metric=None, **kwargs):
    if metric not in METRIC_CONFIG:
        return not_found(metric)
    return html.Div(
        trend_panel(PREFIX, metric=metric, chips=metric_chips(metric)),
        className="trend-page",
    )


register_trend_callbacks(PREFIX)
