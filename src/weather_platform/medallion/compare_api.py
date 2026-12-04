"""
Compare the live API with the medallion API (api-v2).

Calls the same endpoints on both and prints where they differ: stations,
latest readings, and the history buckets for every window and station.
It only reads; it changes nothing.

Run it inside the compose network, so both APIs are reachable by name:

    docker compose --profile medallion run --rm --no-deps api-v2 \
        python -m weather_platform.medallion.compare_api
"""

import math
import os
import sys

import requests


OLD_API_URL = os.getenv("COMPARE_OLD_API_URL", "http://api:8000")
NEW_API_URL = os.getenv("COMPARE_NEW_API_URL", "http://api-v2:8000")

WINDOWS = ("day", "week", "month", "year")

LATEST_FIELDS = (
    "temperature",
    "wind_speed",
    "wind_direction",
    "humidity",
    "pressure",
    "lux",
    "rain_inches",
)

HISTORY_FIELDS = (
    "vel_avg_mph",
    "temps_avg_f",
    "tempb_avg_f",
    "hum_avg_pct",
    "pres_avg_pa",
    "lux_avg_lx",
    "rain_inc_in",
)

# The old pipeline stores calm wind as -1 degrees; the new one as empty.
CALM_DIRECTION = -1


def values_match(old, new, tolerance=0.01):
    """
    True when two values agree: both empty, or numbers within tolerance.

    The tolerance is relative for large numbers (pressure in Pa) and
    absolute for small ones.
    """
    if old is None or new is None:
        return old is None and new is None

    if isinstance(old, (int, float)) and isinstance(new, (int, float)):
        return math.isclose(old, new, rel_tol=1e-6, abs_tol=tolerance)

    return old == new


def compare_latest(old_rows, new_rows):
    """
    Compare /latest responses. Returns a list of difference lines.
    """
    lines = []
    old_by_station = {row["station"]: row for row in old_rows}
    new_by_station = {row["station"]: row for row in new_rows}

    for station in sorted(set(old_by_station) | set(new_by_station)):
        old = old_by_station.get(station)
        new = new_by_station.get(station)

        if old is None or new is None:
            side = "new" if old is None else "old"
            lines.append(f"{station}: only in the {side} API")
            continue

        if old["dt"] != new["dt"]:
            lines.append(
                f"{station}: newest reading old {old['dt']} "
                f"vs new {new['dt']} (check again in a minute)"
            )
            continue

        for field in LATEST_FIELDS:
            old_value = old.get(field)
            new_value = new.get(field)

            if values_match(old_value, new_value):
                continue

            if (
                field == "wind_direction"
                and old_value == CALM_DIRECTION
                and new_value is None
            ):
                lines.append(
                    f"{station}: wind_direction calm (old -1, new empty) "
                    "- expected"
                )
                continue

            lines.append(
                f"{station}: {field} old {old_value} vs new {new_value}"
            )

    return lines


def compare_history(old_rows, new_rows):
    """
    Compare /history responses for one window and station.

    Returns a summary dict: bucket counts, buckets only on one side,
    and for buckets on both sides, how many differ per field.
    """
    old_by_bucket = {row["bucket_ts"]: row for row in old_rows}
    new_by_bucket = {row["bucket_ts"]: row for row in new_rows}
    shared = sorted(set(old_by_bucket) & set(new_by_bucket))

    field_differences = {}

    for field in HISTORY_FIELDS:
        differing = [
            bucket
            for bucket in shared
            if not values_match(
                old_by_bucket[bucket].get(field),
                new_by_bucket[bucket].get(field),
            )
        ]
        if differing:
            field_differences[field] = differing

    return {
        "old_buckets": len(old_by_bucket),
        "new_buckets": len(new_by_bucket),
        "only_old": sorted(set(old_by_bucket) - set(new_by_bucket)),
        "only_new": sorted(set(new_by_bucket) - set(old_by_bucket)),
        "field_differences": field_differences,
    }


def history_lines(window, station, summary):
    """
    Turn a compare_history summary into readable lines.
    """
    label = f"{window:<5} {station}"
    lines = [
        f"{label}: buckets old {summary['old_buckets']}, "
        f"new {summary['new_buckets']}"
    ]

    for side in ("only_old", "only_new"):
        buckets = summary[side]
        if buckets:
            lines.append(
                f"    {len(buckets)} bucket(s) {side.replace('_', ' in ')}: "
                f"{buckets[0]} .. {buckets[-1]}"
            )

    for field, buckets in summary["field_differences"].items():
        lines.append(
            f"    {field}: {len(buckets)} bucket(s) differ, "
            f"first {buckets[0]}, last {buckets[-1]}"
        )

    return lines


def get_json(base_url, path, params=None):
    """
    GET a JSON endpoint. A 404 (no rows) counts as an empty list.
    """
    response = requests.get(f"{base_url}{path}", params=params, timeout=60)

    if response.status_code == 404:
        return []

    response.raise_for_status()
    return response.json()


def main():
    print(f"Old API: {OLD_API_URL}")
    print(f"New API: {NEW_API_URL}")

    for base_url in (OLD_API_URL, NEW_API_URL):
        response = requests.get(f"{base_url}/health/data", timeout=30)
        print(f"{base_url}/health/data -> {response.status_code} "
              f"{response.text}")

    print("\n== /latest ==")
    old_latest = get_json(OLD_API_URL, "/latest")
    new_latest = get_json(NEW_API_URL, "/latest")
    latest_lines = compare_latest(old_latest, new_latest)
    print("\n".join(latest_lines) if latest_lines else "identical")

    stations = sorted(
        {row["station"] for row in old_latest}
        | {row["station"] for row in new_latest}
    )

    print("\n== /history ==")
    for window in WINDOWS:
        for station in stations:
            params = {"window": window, "station": station}
            summary = compare_history(
                get_json(OLD_API_URL, "/history", params),
                get_json(NEW_API_URL, "/history", params),
            )
            print("\n".join(history_lines(window, station, summary)))

    print(
        "\nBuckets at the start or end of a window can differ when the two "
        "refreshes ran a minute apart. Differences in the middle of a "
        "window are worth a look."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
