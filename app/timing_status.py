"""
timing_status.py — pure status rules for the "PowerPi Timing" MQTT sensors.

No I/O and no imports from the rest of the app, so it can be unit tested
on its own (tests/test_timing_status.py).

evaluate(snapshot, thresholds, now) -> (status, reason)

    status   "green", "amber" or "red"   (worst rule wins)
    reason   plain-English explanation of the worst level

Snapshot keys (any may be None when the data is missing):
    cycle_time           unix time of the last poller cycle
    errors               list of poller error strings ("chrony: ...", "gnss: ...",
                         "system: ...", "db write: ...")
    pps_state            chrony state of the PPS source ("best", "combined", ...)
    pps_offset_mean_ns   5-minute mean PPS offset, ns (signed)
    jitter_ns            chrony tracking rms_offset_ns
    stratum              chrony stratum
    fix_mode             gpsd fix mode: 0/1 no fix, 2 = 2D, 3 = 3D
    sats_used_mean       5-minute mean of satellites used
    dispersion_mean_us   5-minute mean root dispersion, us
    cpu_temp_mean_c      5-minute mean CPU temperature
    disk_mean_pct        5-minute mean disk usage, percent

RED   : PPS source not "best"; stratum not 1; no fix; readings older than
        STALE_AFTER_S; chrony or gnss collector error; any critical threshold;
        missing chrony/GPS data (missing data never shows green)
AMBER : 2D fix only; system collector error; any warning threshold;
        missing system data or missing data needed for a warning check
GREEN : everything else

Thresholds use the same comparisons as the web dashboard's badge
(api/overview.py): offset |mean| >= limit, dispersion >= limit,
satellites <= limit, temperature >= limit, disk >= limit. Jitter limits are
applied only if the caller passes jitter_warning_ns / jitter_critical_ns.
"""

GREEN, AMBER, RED = "green", "amber", "red"
STALE_AFTER_S = 60

DEFAULT_THRESHOLDS = {
    "offset_warning_ns": 100,
    "offset_critical_ns": 500,
    "dispersion_warning_us": 15,
    "min_satellites_warning": 4,
    "min_satellites_critical": 3,
    "cpu_temp_warning_c": 70,
    "cpu_temp_critical_c": 80,
    "disk_warning_pct": 80,
    "disk_critical_pct": 90,
}


def _fmt(v, nd=0):
    return ("%%.%df" % nd) % v


def evaluate(snapshot, thresholds=None, now=None):
    """Return (status, reason) for one snapshot. Pure function."""
    s = snapshot or {}
    t = dict(DEFAULT_THRESHOLDS)
    t.update(thresholds or {})
    red, amber = [], []

    # ── Freshness and collector errors ────────────────────────────────────
    cycle_time = s.get("cycle_time")
    if cycle_time is None:
        red.append("No readings from the poller yet")
    elif now is not None and now - cycle_time > STALE_AFTER_S:
        red.append("Readings are %d s old" % int(now - cycle_time))

    for err in s.get("errors") or []:
        e = str(err)
        if e.startswith("chrony:"):
            red.append("Chrony collector error")
        elif e.startswith("gnss:"):
            red.append("GPS collector error")
        elif e.startswith("system:"):
            amber.append("System collector error")
        else:
            amber.append("Poller error: %s" % e.split(":")[0])

    # ── Chrony ────────────────────────────────────────────────────────────
    pps_state = s.get("pps_state")
    if pps_state is None:
        red.append("No PPS source in chrony")
    elif pps_state != "best":
        red.append("PPS is not chrony's selected source (state: %s)" % pps_state)

    stratum = s.get("stratum")
    if stratum is None:
        red.append("Stratum unknown")
    elif stratum != 1:
        red.append("Stratum is %s, not 1" % stratum)

    off = s.get("pps_offset_mean_ns")
    if off is None:
        red.append("No PPS offset readings in the last 5 minutes")
    elif abs(off) >= t["offset_critical_ns"]:
        red.append("PPS offset %s ns is at or over the %s ns limit"
                   % (_fmt(off, 1), t["offset_critical_ns"]))
    elif abs(off) >= t["offset_warning_ns"]:
        amber.append("PPS offset %s ns is at or over the %s ns warning level"
                     % (_fmt(off, 1), t["offset_warning_ns"]))

    jit = s.get("jitter_ns")
    if jit is None:
        red.append("No jitter reading from chrony")
    elif t.get("jitter_critical_ns") is not None and jit >= t["jitter_critical_ns"]:
        red.append("Jitter %s ns is at or over the %s ns limit"
                   % (_fmt(jit), t["jitter_critical_ns"]))
    elif t.get("jitter_warning_ns") is not None and jit >= t["jitter_warning_ns"]:
        amber.append("Jitter %s ns is at or over the %s ns warning level"
                     % (_fmt(jit), t["jitter_warning_ns"]))

    disp = s.get("dispersion_mean_us")
    if disp is None:
        amber.append("No root dispersion reading")
    elif disp >= t["dispersion_warning_us"]:
        amber.append("Root dispersion %s us is at or over the %s us warning level"
                     % (_fmt(disp, 1), t["dispersion_warning_us"]))

    # ── GPS ───────────────────────────────────────────────────────────────
    fix = s.get("fix_mode")
    if fix is None or fix < 2:
        red.append("No GPS fix")
    elif fix == 2:
        amber.append("2D fix only")

    sats = s.get("sats_used_mean")
    if sats is None:
        red.append("No satellite count")
    elif sats <= t["min_satellites_critical"]:
        red.append("Only %s satellites in use" % _fmt(sats))
    elif sats <= t["min_satellites_warning"]:
        amber.append("Only %s satellites in use" % _fmt(sats))

    # ── PowerPi health ────────────────────────────────────────────────────
    temp = s.get("cpu_temp_mean_c")
    if temp is None:
        amber.append("No CPU temperature reading")
    elif temp >= t["cpu_temp_critical_c"]:
        red.append("CPU temperature %s °C is at or over %s °C" % (_fmt(temp, 1), t["cpu_temp_critical_c"]))
    elif temp >= t["cpu_temp_warning_c"]:
        amber.append("CPU temperature %s °C is at or over %s °C" % (_fmt(temp, 1), t["cpu_temp_warning_c"]))

    disk = s.get("disk_mean_pct")
    if disk is None:
        amber.append("No disk usage reading")
    elif disk >= t["disk_critical_pct"]:
        red.append("Disk %s%% full (limit %s%%)" % (_fmt(disk), t["disk_critical_pct"]))
    elif disk >= t["disk_warning_pct"]:
        amber.append("Disk %s%% full (warning at %s%%)" % (_fmt(disk), t["disk_warning_pct"]))

    if red:
        return RED, "; ".join(_dedupe(red))
    if amber:
        return AMBER, "; ".join(_dedupe(amber))
    return GREEN, "All good: stratum 1, PPS selected, %dD fix, offset %s ns" % (
        fix, _fmt(off, 1))


def _dedupe(items):
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out

