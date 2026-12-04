"""
The sun or moon icon beside the temperature on the Now page.

icon_key() picks what to show from the same readings as the sky
backdrop (see weather_scene.py); icon_svg() draws it. The moon is drawn
in its real phase for the current time.

Everything here is pure, so it can be unit tested without the API.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from urllib.parse import quote

from weather_platform.dashboard.weather_scene import DAYLIGHT_LUX, OVERCAST_RATIO


# ---------------------------------------------------------
# Moon phase
# ---------------------------------------------------------

# A known new moon (2000-01-06 18:14 UTC) and the mean synodic month.
REFERENCE_NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
SYNODIC_DAYS = 29.530588853

# Less lit than this, the moon is drawn as its faint outline only.
NEW_MOON_LIT = 0.01


def moon_phase(when: datetime) -> float:
    """Position in the lunar cycle: 0 new, 0.25 first quarter, 0.5 full,
    0.75 last quarter, back towards 1 (new). A naive time counts as UTC."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    days = (when - REFERENCE_NEW_MOON).total_seconds() / 86400
    return (days / SYNODIC_DAYS) % 1.0


def moon_lit_fraction(phase: float) -> float:
    """Share of the moon's face that is lit, 0 to 1."""
    return (1 - math.cos(2 * math.pi * phase)) / 2


def moon_name(phase: float) -> str:
    """Everyday name of the phase, for the icon's alt text."""
    names = (
        (0.03, "New moon"),
        (0.22, "Waxing crescent moon"),
        (0.28, "First quarter moon"),
        (0.47, "Waxing gibbous moon"),
        (0.53, "Full moon"),
        (0.72, "Waning gibbous moon"),
        (0.78, "Last quarter moon"),
        (0.97, "Waning crescent moon"),
    )
    for upper, name in names:
        if phase < upper:
            return name
    return "New moon"


def moon_lit_path(phase: float) -> str | None:
    """SVG path (100 x 100 box, radius 40) of the lit part, or None near
    a new moon. Waxing is lit on the right, waning on the left."""
    if moon_lit_fraction(phase) < NEW_MOON_LIT:
        return None
    rx = abs(math.cos(2 * math.pi * phase)) * 40
    waxing = phase < 0.5
    crescent = phase < 0.25 or phase > 0.75
    limb = 1 if waxing else 0
    if waxing:
        terminator = 0 if crescent else 1
    else:
        terminator = 1 if crescent else 0
    return f"M 50 10 A 40 40 0 0 {limb} 50 90 A {rx:.2f} 40 0 0 {terminator} 50 10 Z"


# ---------------------------------------------------------
# Which icon
# ---------------------------------------------------------

ICON_KEYS = (
    "sunrise", "sun-warm", "sun-midday", "sunset",
    "partly", "overcast", "rain", "snow", "fog", "moon",
)

PARTLY_RATIO = 0.70     # daylight below 70% of clear-sky (above overcast): partly cloudy
# Partly cloudy is only judged from 10 AM to before 2 PM. Early and late
# in the day the light changes fast, so the clear-sky reference (the
# brightest reading within 30 minutes of this time) makes a clear sky
# look dimmed.
PARTLY_FROM = 10
PARTLY_BEFORE = 14
WARM_SUN_BEFORE = 10    # clear-day sun is warmer before 10 AM ...
WARM_SUN_FROM = 15      # ... and from 3 PM


def icon_key(
    tod: str,
    weather: str,
    hour: int,
    lux: float | None = None,
    reference_lux: float | None = None,
) -> str:
    """One of ICON_KEYS for a scene from weather_scene."""
    if weather in ("rain", "snow", "fog"):
        return weather
    if tod == "night":
        return "moon"
    if tod == "dawn":
        return "sunrise"
    if tod == "dusk":
        return "sunset"
    if weather == "overcast":
        return "overcast"
    if (
        PARTLY_FROM <= hour < PARTLY_BEFORE
        and lux is not None
        and reference_lux
        and reference_lux >= DAYLIGHT_LUX
        and OVERCAST_RATIO * reference_lux <= lux < PARTLY_RATIO * reference_lux
    ):
        return "partly"
    if hour < WARM_SUN_BEFORE or hour >= WARM_SUN_FROM:
        return "sun-warm"
    return "sun-midday"


ICON_LABELS = {
    "sunrise": "Sunrise",
    "sun-warm": "Sunny",
    "sun-midday": "Sunny",
    "sunset": "Sunset",
    "partly": "Partly cloudy",
    "overcast": "Overcast",
    "rain": "Rain",
    "snow": "Snow",
    "fog": "Fog",
}


def icon_label(key: str, phase: float) -> str:
    return moon_name(phase) if key == "moon" else ICON_LABELS.get(key, "Sky")


# ---------------------------------------------------------
# Drawing (100 x 100 SVG)
# ---------------------------------------------------------

SUN_COLOURS = {  # top, bottom of the sun's gradient
    "sunrise": ("#E8553A", "#FFA24A"),
    "sun-warm": ("#F5A23A", "#FFD45A"),
    "sun-midday": ("#F7C33E", "#FBE85A"),
    "sunset": ("#D9432F", "#FF8B3D"),
    "cloudy": ("#F7C33E", "#FBE85A"),
}

CLOUD = (
    "M27 80 C17 80 12 72 16 65 C19 59 25 57 30 58 C31 47 41 40 51 43 "
    "C57 34 72 35 76 47 C86 47 92 55 90 64 C89 73 83 80 74 80 Z"
)

# Plain sun and moon are drawn a little smaller than the cloud icons,
# so every icon fills the same box evenly.
ROUND_SCALE = 0.76


def _sun_defs(top: str, bottom: str) -> str:
    return (
        '<linearGradient id="sun" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/></linearGradient>'
        '<linearGradient id="frost" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#FFFFFF" stop-opacity=".72"/><stop offset="1" stop-color="#FFFFFF" stop-opacity=".96"/></linearGradient>'
        '<linearGradient id="grey" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#D5DAE3" stop-opacity=".8"/><stop offset="1" stop-color="#EEF1F5" stop-opacity=".95"/></linearGradient>'
        '<linearGradient id="dark" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#8F98A8" stop-opacity=".9"/><stop offset="1" stop-color="#C3CAD6" stop-opacity=".97"/></linearGradient>'
    )


def _round(body: str) -> str:
    """Scale a centred, round icon down to ROUND_SCALE."""
    shift = 50 * (1 - ROUND_SCALE)
    return f'<g transform="translate({shift:.1f} {shift:.1f}) scale({ROUND_SCALE})">{body}</g>'


def _storm_clouds() -> str:
    return (
        f'<path d="{CLOUD}" fill="url(#dark)" transform="translate(-8 -18) scale(.85)"/>'
        f'<path d="{CLOUD}" fill="url(#grey)" transform="translate(4 -6)"/>'
    )


def _moon(phase: float) -> str:
    ring = '<circle cx="50" cy="50" r="39.5" fill="none" stroke="#E6E8EE" stroke-opacity=".12" stroke-width="1"/>'
    lit = moon_lit_path(phase)
    if lit is None:
        return ring
    craters = "".join(
        f'<circle cx="{x}" cy="{y}" r="{r}" opacity="{o}"/>'
        for x, y, r, o in (
            (31, 46, 8, .38), (40, 60, 9, .42), (29, 63, 5, .35), (55, 68, 6.5, .38),
            (66, 62, 5, .32), (58, 36, 5.5, .28), (42, 30, 4, .25), (72, 44, 3.5, .25),
        )
    )
    return (
        '<defs><radialGradient id="face" cx="45%" cy="42%" r="62%">'
        '<stop offset="0" stop-color="#F1F2F4"/><stop offset=".8" stop-color="#DCDDE1"/><stop offset="1" stop-color="#C9CBD1"/></radialGradient>'
        '<filter id="halo" x="-40%" y="-40%" width="180%" height="180%"><feGaussianBlur stdDeviation="3.2"/></filter>'
        '<filter id="soft"><feGaussianBlur stdDeviation="1.1"/></filter>'
        f'<clipPath id="lit"><path d="{lit}"/></clipPath></defs>'
        f'{ring}<path d="{lit}" fill="#FFFFFF" opacity=".55" filter="url(#halo)"/>'
        '<g clip-path="url(#lit)"><circle cx="50" cy="50" r="40" fill="url(#face)"/>'
        f'<g fill="#9A9CA3" filter="url(#soft)">{craters}</g></g>'
        f'<path d="{lit}" fill="none" stroke="#FFFFFF" stroke-opacity=".7" stroke-width=".9"/>'
    )


def icon_svg(key: str, phase: float = 0.5) -> str:
    """The icon for `key` (one of ICON_KEYS) as a standalone SVG."""
    if key == "moon":
        body = _round(_moon(phase))
    else:
        top, bottom = SUN_COLOURS.get(key, SUN_COLOURS["cloudy"])
        body = f"<defs>{_sun_defs(top, bottom)}</defs>"
        if key == "partly":
            body += f'<circle cx="38" cy="38" r="24" fill="url(#sun)"/><path d="{CLOUD}" fill="url(#frost)"/>'
        elif key == "overcast":
            body += (
                '<circle cx="34" cy="32" r="18" fill="url(#sun)" opacity=".85"/>'
                f'<path d="{CLOUD}" fill="url(#grey)" transform="translate(-10 -16) scale(.85)"/>'
                f'<path d="{CLOUD}" fill="url(#frost)" transform="translate(4 2)"/>'
            )
        elif key == "rain":
            body += _storm_clouds() + (
                '<g stroke="#7FB2F0" stroke-width="3.2" stroke-linecap="round">'
                '<line x1="36" y1="82" x2="33" y2="91"/><line x1="50" y1="82" x2="47" y2="91"/>'
                '<line x1="64" y1="82" x2="61" y2="91"/><line x1="78" y1="82" x2="75" y2="91"/></g>'
            )
        elif key == "snow":
            body += _storm_clouds() + "".join(
                f'<circle cx="{x}" cy="{y}" r="2.6" fill="#FFFFFF"/>'
                for x, y in ((36, 86), (50, 88), (64, 86), (78, 88), (43, 95), (57, 96), (71, 95))
            )
        elif key == "fog":
            body += _storm_clouds().replace("url(#dark)", "url(#grey)") + (
                '<g stroke="#E6EAF0" stroke-width="3" stroke-linecap="round" opacity=".8">'
                '<line x1="22" y1="86" x2="70" y2="86"/><line x1="34" y1="93" x2="84" y2="93"/></g>'
            )
        else:
            body += _round('<circle cx="50" cy="50" r="40" fill="url(#sun)"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">{body}</svg>'


def icon_src(key: str, phase: float = 0.5) -> str:
    """The icon as a data: URL for an <img>."""
    return "data:image/svg+xml;charset=utf-8," + quote(icon_svg(key, phase))


def key_from_class(class_name: str | None) -> str | None:
    """The icon key from the page's class list ("... icon-moon ...")."""
    for part in (class_name or "").split():
        if part.startswith("icon-") and part[5:] in ICON_KEYS:
            return part[5:]
    return None
