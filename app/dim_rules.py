"""
dim_rules.py — Night dimming rules for the LED display (pure functions, no I/O).

Settings (config.json "display" block)
--------------------------------------
    dim_enabled      bool    the "Dim at night" switch
    dim_start        "HH:MM" local time the dim period starts
    dim_end          "HH:MM" local time it ends (may be earlier: crosses midnight)
    dim_brightness   0-15    the dim level
    dim_override_at  epoch seconds or None (set by the override rule below)

Dim hours are PowerPi's local time (Europe/London, so they follow GMT/BST).
Equal start and end means an empty period: the display never dims.

Override rule
-------------
* A brightness change from Home Assistant or the keyboard during dim hours,
  while the switch is on: the new brightness applies at once, the switch turns
  off, and dim_override_at records when. The switch turns itself back on when
  that dim period ends (tick()).
* A brightness change outside dim hours, or while the switch is already off,
  leaves the switch alone.
* The switch turned off by hand: stays off (any override is cleared, so it is
  not turned back on).
* The switch turned on: clears any override; inside dim hours it dims at once.
* The override is stored in config.json, so it survives a restart. Its end is
  worked out from the *current* hours each time, so it still ends correctly if
  PowerPi was off at the end time or the hours were changed meanwhile:
  the override ends as soon as the time is outside the dim hours, or once the
  dim period that contained the override (with the current hours) has ended.

Times are compared as naive local datetimes; dim_override_at is stored as an
epoch (time.time()) and converted with datetime.fromtimestamp (local time).
"""

import datetime
import re

LEVEL_MIN, LEVEL_MAX = 0, 15
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(?:\.\d{1,6})?)?$")


# ── Validation ────────────────────────────────────────────────────────────────

def parse_time(value):
    """'HH:MM' or 'HH:MM:SS[.ffffff]' (what HA's time entity sends) -> 'HH:MM'.
    Anything else -> None. Seconds are dropped (the settings page uses minutes)."""
    if not isinstance(value, str):
        return None
    m = _TIME_RE.match(value.strip())
    if not m:
        return None
    return f"{m.group(1)}:{m.group(2)}"


def parse_level(value):
    """A whole number 0-15 (int, or a string like '3' or '3.0') -> int. Else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        n = int(value)
    elif isinstance(value, str):
        try:
            f = float(value.strip())
        except ValueError:
            return None
        if f != f or not f.is_integer():          # NaN or a fraction
            return None
        n = int(f)
    else:
        return None
    return n if LEVEL_MIN <= n <= LEVEL_MAX else None


def parse_switch(value):
    """'ON' / 'OFF' (any case) -> True / False. Else None."""
    if not isinstance(value, str):
        return None
    v = value.strip().upper()
    return True if v == "ON" else False if v == "OFF" else None


def parse_bool(value):
    """A JSON boolean -> itself. Else None (the settings page sends true/false)."""
    return value if isinstance(value, bool) else None


# ── Dim hours ─────────────────────────────────────────────────────────────────

def _minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _hours(cfg):
    """(start, end) as 'HH:MM' from cfg, or None if either is invalid."""
    start = parse_time(cfg.get("dim_start", "22:00"))
    end = parse_time(cfg.get("dim_end", "07:00"))
    if start is None or end is None:
        return None
    return start, end


def in_window(now, start, end):
    """True if local datetime `now` is inside [start, end). Crosses midnight if
    end < start. Equal start and end -> never."""
    s, e = _minutes(start), _minutes(end)
    n = now.hour * 60 + now.minute
    if s == e:
        return False
    if s < e:
        return s <= n < e
    return n >= s or n < e


def period_end(t, start, end):
    """If local datetime `t` is inside the dim hours, the local datetime at which
    that dim period ends. Otherwise None."""
    if not in_window(t, start, end):
        return None
    eh, em = (int(x) for x in end.split(":"))
    candidate = t.replace(hour=eh, minute=em, second=0, microsecond=0)
    if candidate <= t:
        candidate += datetime.timedelta(days=1)
    return candidate


def dim_hours_now(cfg, now):
    """True if `now` is inside the configured dim hours (ignores the switch)."""
    hours = _hours(cfg)
    return bool(hours) and in_window(now, *hours)


def dim_active(cfg, now):
    """True if the display should be dimmed now: switch on and inside dim hours."""
    return bool(cfg.get("dim_enabled", False)) and dim_hours_now(cfg, now)


def effective_brightness(cfg, now):
    """Brightness to show now: the dim level while dimming, else the normal one."""
    if dim_active(cfg, now):
        return int(cfg.get("dim_brightness", 2))
    return int(cfg.get("brightness", 7))


# ── Override rule ─────────────────────────────────────────────────────────────

def on_brightness_change(cfg, now, now_epoch):
    """Config updates for a brightness change from HA or the keyboard (the new
    brightness itself is saved by the caller)."""
    if dim_active(cfg, now):
        return {"dim_enabled": False, "dim_override_at": float(now_epoch)}
    return {}


def on_switch(cfg, on):
    """Config updates for the switch set by hand (HA, or the settings page when it
    changes the value). Either way any override is cleared."""
    return {"dim_enabled": bool(on), "dim_override_at": None}


def override_active(cfg):
    return cfg.get("dim_override_at") is not None


def tick(cfg, now):
    """Config updates needed now (called every display cycle and at start-up):
    end an override whose dim period is over; drop a stale override marker."""
    at = cfg.get("dim_override_at")
    if at is None:
        return {}
    if cfg.get("dim_enabled", False):
        # Turned back on some other way (e.g. the settings page): nothing to undo.
        return {"dim_override_at": None}
    try:
        t = datetime.datetime.fromtimestamp(float(at))
    except (TypeError, ValueError, OverflowError, OSError):
        return {"dim_enabled": True, "dim_override_at": None}   # unreadable: end it
    hours = _hours(cfg)
    if hours is None or not in_window(now, *hours):
        return {"dim_enabled": True, "dim_override_at": None}
    end = period_end(t, *hours)
    if end is None or now >= end:
        return {"dim_enabled": True, "dim_override_at": None}
    return {}
