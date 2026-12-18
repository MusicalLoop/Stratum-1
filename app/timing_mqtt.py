"""
timing_mqtt.py — "PowerPi Timing" sensors for Home Assistant over MQTT.

Shares the MQTT connection of display_mqtt.py (which calls the hooks below)
and uses Home Assistant MQTT discovery, like the display does, but as a
separate device named "PowerPi Timing". Readings come from the poller
in-process (poller.get_latest() and its ring buffer); the web API is not used.

Hooks called by display_mqtt.py (every call is wrapped there, so a failure
here can never stop the display bridge):
    publish_discovery(client)   on connect and when HA sends its birth message
    tick(client, force=False)   from the bridge loop (1 s); publishes every
                                PUBLISH_EVERY seconds, or now if force=True

Entities (sensor.powerpi_timing_*)
    pps_offset          ns, 5-minute mean PPS offset (signed), as /api/overview
    jitter              ns, chrony tracking rms_offset_ns
    satellites_used     count
    satellites_visible  count
    satellites          text, "14 of 20"
    fix                 text, "3D" / "2D" / "No fix"
    stratum             number
    reference           text, chrony reference name
    cpu_temperature     °C
    disk_used           %
    status              enum green / amber / red  (rules: timing_status.py)
    status_reason       text

Offsets are always published in ns, whatever offset_display_unit says.

Availability: the display bridge's availability topic (LWT "offline" when the
service or broker connection dies) and expire_after on every sensor, so the
sensors become unavailable if the service stops publishing.

Topic: stratum1/timing/state (JSON, not retained)
"""

import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
import poller
import timing_status

logger = logging.getLogger(__name__)

DEVICE_ID     = "powerpi_timing"
STATE_TOPIC   = "stratum1/timing/state"
PUBLISH_EVERY = 10          # seconds
EXPIRE_AFTER  = 45          # seconds without a state message -> unavailable
STATUS_WINDOW_MIN = 5       # rolling window for threshold checks (as the web badge)
REASON_MAX    = 250         # HA state length limit is 255

# Thresholds passed to the status rules: the ones the web dashboard itself
# applies (api/overview.py). jitter_*_ns exist in config but are not used
# anywhere in PowerPi, and today's normal jitter is far above them.
THRESHOLD_KEYS = ("offset_warning_ns", "offset_critical_ns", "dispersion_warning_us",
                  "min_satellites_warning", "min_satellites_critical",
                  "cpu_temp_warning_c", "cpu_temp_critical_c",
                  "disk_warning_pct", "disk_critical_pct")

_last_publish = 0.0


# ── Readings ──────────────────────────────────────────────────────────────────

def _round(v, nd):
    return None if v is None else round(float(v), nd)


def read_snapshot(now=None):
    """Collect everything the sensors and status rules need from the poller."""
    now = time.time() if now is None else now
    latest   = poller.get_latest()
    errors   = list(latest.get("errors") or [])
    chrony   = latest.get("chrony") or {}
    tracking = chrony.get("tracking") or {}
    sources  = chrony.get("sources") or []
    gnss     = latest.get("gnss") or {}
    tpv      = gnss.get("tpv") or {}
    sky      = gnss.get("sky") or {}
    system   = latest.get("system") or {}
    pps      = next((s for s in sources if s.get("is_pps")), None)

    smooth = config.get("smoothing_window_minutes", 5)
    pps_stats = poller.get_rolling_stats("chrony", "pps_offset_ns", minutes=smooth)

    def mean(src, metric):
        return poller.get_rolling_mean(src, metric, minutes=STATUS_WINDOW_MIN)

    return {
        "cycle_time":         latest.get("cycle_time"),
        "errors":             errors,
        "pps_state":          pps.get("state") if pps else None,
        "pps_offset_mean_ns": pps_stats["mean"] if pps_stats else None,
        "jitter_ns":          tracking.get("rms_offset_ns"),
        "stratum":            tracking.get("stratum"),
        "reference":          tracking.get("reference_name"),
        "fix_mode":           tpv.get("fix_mode"),
        "fix_mode_name":      tpv.get("fix_mode_name"),
        "sats_used":          sky.get("sats_used"),
        "sats_visible":       sky.get("sats_visible"),
        "sats_used_mean":     mean("gnss", "sats_used"),
        "dispersion_mean_us": mean("chrony", "root_dispersion_us"),
        "cpu_temp_c":         system.get("cpu_temp_c"),
        "disk_pct":           system.get("disk_usage_pct"),
        "cpu_temp_mean_c":    mean("system", "cpu_temp_c"),
        "disk_mean_pct":      mean("system", "disk_usage_pct"),
        "now":                now,
    }


def build_state(snap):
    """Turn a snapshot into the JSON state message (values in display units)."""
    thresholds = {k: config.get(k, timing_status.DEFAULT_THRESHOLDS[k]) for k in THRESHOLD_KEYS}
    status, reason = timing_status.evaluate(snap, thresholds, snap["now"])

    errors = snap.get("errors") or []
    ct = snap.get("cycle_time")
    stale = ct is None or snap["now"] - ct > timing_status.STALE_AFTER_S
    chrony_ok = not stale and not any(str(e).startswith("chrony:") for e in errors)
    gnss_ok   = not stale and not any(str(e).startswith("gnss:") for e in errors)
    system_ok = not stale and not any(str(e).startswith("system:") for e in errors)

    def keep(ok, v):
        return v if ok else None   # never show stale or failed readings as current

    used, vis = keep(gnss_ok, snap.get("sats_used")), keep(gnss_ok, snap.get("sats_visible"))
    mode = keep(gnss_ok, snap.get("fix_mode"))
    if mode is None:
        fix = None
    elif mode >= 2:
        fix = snap.get("fix_mode_name") or ("3D" if mode == 3 else "2D")
    else:
        fix = "No fix"

    return {
        "pps_offset_ns":      _round(keep(chrony_ok, snap.get("pps_offset_mean_ns")), 1),
        "jitter_ns":          _round(keep(chrony_ok, snap.get("jitter_ns")), 0),
        "stratum":            keep(chrony_ok, snap.get("stratum")),
        "reference":          keep(chrony_ok, snap.get("reference")),
        "sats_used":          used,
        "sats_visible":       vis,
        "satellites":         ("%s of %s" % (used, vis)) if used is not None and vis is not None else None,
        "fix":                fix,
        "cpu_temp_c":         _round(keep(system_ok, snap.get("cpu_temp_c")), 1),
        "disk_used_pct":      _round(keep(system_ok, snap.get("disk_pct")), 1),
        "status":             status,
        "status_reason":      reason[:REASON_MAX],
    }


# ── Discovery ─────────────────────────────────────────────────────────────────

def _device_block(config_url=None):
    dev = {
        "identifiers":  [DEVICE_ID],
        "name":         "PowerPi Timing",
        "manufacturer": "Andy",
        "model":        "Stratum-1 timing readings",
    }
    if config_url:
        dev["configuration_url"] = config_url
    return dev


# (object_id, name, value key, extra config)
_SENSORS = [
    ("pps_offset", "PPS offset", "pps_offset_ns",
     {"unit_of_measurement": "ns", "state_class": "measurement",
      "suggested_display_precision": 1, "icon": "mdi:pulse"}),
    ("jitter", "Jitter", "jitter_ns",
     {"unit_of_measurement": "ns", "state_class": "measurement",
      "suggested_display_precision": 0, "icon": "mdi:sine-wave"}),
    ("satellites_used", "Satellites used", "sats_used",
     {"unit_of_measurement": "satellites", "state_class": "measurement",
      "icon": "mdi:satellite-variant"}),
    ("satellites_visible", "Satellites visible", "sats_visible",
     {"unit_of_measurement": "satellites", "state_class": "measurement",
      "icon": "mdi:satellite-variant"}),
    ("satellites", "Satellites", "satellites", {"icon": "mdi:satellite-variant"}),
    ("fix", "Fix", "fix", {"icon": "mdi:crosshairs-gps"}),
    ("stratum", "Stratum", "stratum",
     {"state_class": "measurement", "icon": "mdi:layers-outline"}),
    ("reference", "Reference", "reference", {"icon": "mdi:clock-check-outline"}),
    ("cpu_temperature", "CPU temperature", "cpu_temp_c",
     {"device_class": "temperature", "unit_of_measurement": "°C",
      "state_class": "measurement", "suggested_display_precision": 1}),
    ("disk_used", "Disk used", "disk_used_pct",
     {"unit_of_measurement": "%", "state_class": "measurement",
      "suggested_display_precision": 1, "icon": "mdi:harddisk"}),
    ("status", "Status", "status",
     {"device_class": "enum", "options": ["green", "amber", "red"],
      "icon": "mdi:list-status"}),
    ("status_reason", "Status reason", "status_reason", {"icon": "mdi:information-outline"}),
]


def discovery_payloads(prefix, availability_topic, config_url=None):
    """Return [(topic, payload_dict)] for every timing sensor."""
    out = []
    for object_id, name, key, extra in _SENSORS:
        cfg = {
            "name":               name,
            "unique_id":          f"{DEVICE_ID}_{object_id}",
            "state_topic":        STATE_TOPIC,
            "value_template":     "{{ value_json.%s }}" % key,
            "availability_topic": availability_topic,
            "expire_after":       EXPIRE_AFTER,
            "device":             _device_block(config_url),
            **extra,
        }
        out.append((f"{prefix}/sensor/{DEVICE_ID}/{object_id}/config", cfg))
    return out


# ── Hooks for display_mqtt.py ─────────────────────────────────────────────────

def _mqtt_cfg():
    m = config.get("mqtt", {}) or {}
    return (m.get("discovery_prefix", "homeassistant"),
            f"{m.get('base_topic', 'stratum1/display')}/availability")


def publish_discovery(client, config_url=None):
    prefix, avail = _mqtt_cfg()
    payloads = discovery_payloads(prefix, avail, config_url)
    for topic, payload in payloads:
        client.publish(topic, json.dumps(payload), qos=1, retain=True)
    logger.info("Timing MQTT discovery published (%d sensors)", len(payloads))


def tick(client, force=False):
    """Publish the timing state every PUBLISH_EVERY seconds (or now if force)."""
    global _last_publish
    now = time.time()
    if not force and now - _last_publish < PUBLISH_EVERY:
        return
    _last_publish = now
    state = build_state(read_snapshot(now))
    client.publish(STATE_TOPIC, json.dumps(state), qos=0, retain=False)
