"""
display_mqtt.py — Home Assistant MQTT bridge for the LED display.

Runs as a daemon thread started by app.py after the display thread.
Publishes Home Assistant MQTT discovery configs so the display appears
in HA as a single device ("PowerPi Display") with no HA YAML needed.

Entities created in Home Assistant
----------------------------------
    light          PowerPi Display        on/off + brightness (0-15)
    number         Brightness             0-15 slider (direct access, same control)
    switch         Rotation               ON = rotate, OFF = hold current page
    switch x8      Rotate: <PAGE>         include/exclude page from rotation
    select         Current page           jump to a page in the rotation
    number         Rotation interval      seconds per page (2-300)
    binary_sensor  Night dim active       read-only, true while the display is dimmed
    switch         Dim at night           night dimming on/off (dim_enabled)
    time  x2       Dim starts / Dim ends  dim hours, PowerPi local time
    number         Dim level              brightness while dimmed (0-15)

Night dim override (dim_rules.py): a brightness change from HA during dim
hours applies at once and turns "Dim at night" off until that dim period ends.

The same connection also carries the "PowerPi Timing" sensors
(timing_mqtt.py) through the _timing() hooks below.

Control path
------------
Commands from HA go through exactly the same calls as the web API:
display.send_command() for live actions, config.save() for settings.
State is read from display.get_state() + config once per second and
published (retained) only when it changes, so changes made from the
web dashboard or keyboard also appear in HA.

Topics (base_topic default: stratum1/display)
------
    <base>/state                 retained JSON state (all entities read this)
    <base>/availability          online / offline (offline is the LWT)
    <base>/power/set             ON | OFF
    <base>/brightness/set        1-15
    <base>/rotation/set          ON | OFF
    <base>/page/<PAGE>/set       ON | OFF
    <base>/current_page/set      page name
    <base>/interval/set          seconds
    <base>/dim_enabled/set       ON | OFF
    <base>/dim_start/set         HH:MM or HH:MM:SS (HA sends HH:MM:SS)
    <base>/dim_end/set           HH:MM or HH:MM:SS
    <base>/dim_level/set         0-15
Invalid values are ignored (logged) and the state is re-published, so HA
shows the real setting again.

Configuration
-------------
config.json "mqtt" block: enabled, host, port, discovery_prefix, base_topic.
Credentials: <ROOT>/mqtt_secrets.json (chmod 600)
    {"username": "...", "password": "..."}
"""

import json
import os
import sys
import threading
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
import dim_rules
import display
from paths import ROOT

try:
    import timing_mqtt
except Exception as _e:          # never let the timing sensors stop the display bridge
    timing_mqtt = None
    logging.getLogger(__name__).error("timing_mqtt unavailable: %s", _e)

logger = logging.getLogger(__name__)

SECRETS_FILE     = os.path.join(ROOT, "mqtt_secrets.json")
DEVICE_ID        = "powerpi_display"
PUBLISH_INTERVAL = 1.0          # seconds between state change checks
INTERVAL_MIN     = 2
INTERVAL_MAX     = 300

_MQTT_DEFAULTS = {
    "enabled":          True,
    "host":             "",
    "port":             1883,
    "discovery_prefix": "homeassistant",
    "base_topic":       "stratum1/display",
}

_thread     = None
_stop_event = threading.Event()
_client     = None
_connected  = threading.Event()
_pub_lock   = threading.Lock()
_last_state = None              # last JSON string published to <base>/state
_local_ip   = None              # PowerPi address used to reach the broker


# ── Config helpers ────────────────────────────────────────────────────────────

def _mqtt_cfg():
    """Return the mqtt config block merged over defaults."""
    cfg = dict(_MQTT_DEFAULTS)
    cfg.update(config.get("mqtt", {}) or {})
    return cfg


def _load_secrets():
    """Return (username, password) from the secrets file, or (None, None)."""
    try:
        with open(SECRETS_FILE, "r") as f:
            s = json.load(f)
        return s.get("username"), s.get("password")
    except FileNotFoundError:
        logger.warning("MQTT secrets file not found: %s", SECRETS_FILE)
    except (json.JSONDecodeError, OSError) as e:
        logger.error("MQTT secrets file unreadable (%s): %s", SECRETS_FILE, e)
    return None, None


def _t(suffix):
    """Build a topic under the configured base topic."""
    return f"{_mqtt_cfg()['base_topic']}/{suffix}"


# ── State ─────────────────────────────────────────────────────────────────────

def _build_state():
    """
    Build the JSON state published to <base>/state.
    Settings come from config (authoritative, updated immediately on save);
    live values (current page, dim) come from the display thread.
    """
    cfg_disp = config.get("display", {}) or {}
    live     = display.get_state()
    pages    = [p for p in cfg_disp.get("pages_enabled", display.ALL_PAGES)
                if p in display.ALL_PAGES]

    return {
        "power":         "ON" if cfg_disp.get("enabled", True) else "OFF",
        "brightness":    int(cfg_disp.get("brightness", 7)),
        "rotation":      "ON" if cfg_disp.get("mode", "rotate") == "rotate" else "OFF",
        "current_page":  live.get("page_name", "TIME"),
        "pages_enabled": pages,
        "interval":      int(cfg_disp.get("rotate_interval_seconds", 10)),
        "dim_active":    "ON" if live.get("dim_active") else "OFF",
        "dim_enabled":   "ON" if cfg_disp.get("dim_enabled", False) else "OFF",
        "dim_start":     _time_state(cfg_disp.get("dim_start", "22:00")),
        "dim_end":       _time_state(cfg_disp.get("dim_end", "07:00")),
        "dim_level":     int(cfg_disp.get("dim_brightness", 2)),
        "dim_override":  "ON" if dim_rules.override_active(cfg_disp) else "OFF",
    }


def _time_state(value):
    """'HH:MM' from config -> 'HH:MM:00' for HA's time entity (None if invalid)."""
    t = dim_rules.parse_time(value)
    return f"{t}:00" if t else None


def _publish_state(force=False):
    """Publish state if it has changed (or always, if force=True)."""
    global _last_state
    if not _connected.is_set() or _client is None:
        return
    payload = json.dumps(_build_state(), sort_keys=True)
    with _pub_lock:
        if force or payload != _last_state:
            _client.publish(_t("state"), payload, qos=1, retain=True)
            _last_state = payload


# ── Discovery ─────────────────────────────────────────────────────────────────

def _device_block():
    dev = {
        "identifiers":  [DEVICE_ID],
        "name":         "PowerPi Display",
        "manufacturer": "Andy",
        "model":        "Dual HT16K33 7-segment",
    }
    if _local_ip:
        dev["configuration_url"] = f"http://{_local_ip}:8080/config"
    return dev


def _discovery_payloads():
    """Return a list of (topic, payload_dict) for every entity."""
    prefix = _mqtt_cfg()["discovery_prefix"]
    common = {
        "availability_topic": _t("availability"),
        "device":             _device_block(),
    }
    out = []

    def add(component, object_id, cfg):
        cfg = {**common, "unique_id": f"{DEVICE_ID}_{object_id}", **cfg}
        out.append((f"{prefix}/{component}/{DEVICE_ID}/{object_id}/config", cfg))

    # Light — on/off + brightness on a native 0-15 scale
    add("light", "display", {
        "name":                       None,    # entity takes the device name
        "icon":                       "mdi:numeric",
        "command_topic":              _t("power/set"),
        "state_topic":                _t("state"),
        "state_value_template":       "{{ value_json.power }}",
        "brightness_command_topic":   _t("brightness/set"),
        "brightness_state_topic":     _t("state"),
        "brightness_value_template":  "{{ value_json.brightness }}",
        "brightness_scale":           15,
    })

    # Brightness as its own slider (same topic as the light's brightness)
    add("number", "brightness", {
        "name":           "Brightness",
        "icon":           "mdi:brightness-6",
        "command_topic":  _t("brightness/set"),
        "state_topic":    _t("state"),
        "value_template": "{{ value_json.brightness }}",
        "min":            0,
        "max":            15,
        "step":           1,
        "mode":           "slider",
    })

    # Rotation on/off
    add("switch", "rotation", {
        "name":           "Rotation",
        "icon":           "mdi:rotate-right",
        "command_topic":  _t("rotation/set"),
        "state_topic":    _t("state"),
        "value_template": "{{ value_json.rotation }}",
    })

    # One switch per page — include/exclude from rotation
    for page in display.ALL_PAGES:
        add("switch", f"page_{page.lower()}", {
            "name":            f"Rotate: {page}",
            "icon":            "mdi:format-list-checks",
            "entity_category": "config",
            "command_topic":   _t(f"page/{page}/set"),
            "state_topic":     _t("state"),
            "value_template":  "{{ 'ON' if '%s' in value_json.pages_enabled else 'OFF' }}" % page,
        })

    # Current page
    add("select", "current_page", {
        "name":           "Current page",
        "icon":           "mdi:page-next-outline",
        "command_topic":  _t("current_page/set"),
        "state_topic":    _t("state"),
        "value_template": "{{ value_json.current_page }}",
        "options":        list(display.ALL_PAGES),
    })

    # Rotation interval
    add("number", "interval", {
        "name":                "Rotation interval",
        "icon":                "mdi:timer-outline",
        "entity_category":     "config",
        "command_topic":       _t("interval/set"),
        "state_topic":         _t("state"),
        "value_template":      "{{ value_json.interval }}",
        "min":                 INTERVAL_MIN,
        "max":                 INTERVAL_MAX,
        "step":                1,
        "mode":                "box",
        "unit_of_measurement": "s",
    })

    # Night dim active (read-only)
    add("binary_sensor", "dim_active", {
        "name":            "Night dim active",
        "icon":            "mdi:weather-night",
        "entity_category": "diagnostic",
        "state_topic":     _t("state"),
        "value_template":  "{{ value_json.dim_active }}",
    })

    # Night dimming controls
    add("switch", "dim_enabled", {
        "name":           "Dim at night",
        "icon":           "mdi:weather-night",
        "command_topic":  _t("dim_enabled/set"),
        "state_topic":    _t("state"),
        "value_template": "{{ value_json.dim_enabled }}",
    })
    for key, label in (("dim_start", "Dim starts"), ("dim_end", "Dim ends")):
        add("time", key, {
            "name":           label,
            "icon":           "mdi:clock-outline",
            "command_topic":  _t(f"{key}/set"),
            "state_topic":    _t("state"),
            "value_template": "{{ value_json.%s }}" % key,
        })
    add("number", "dim_level", {
        "name":           "Dim level",
        "icon":           "mdi:brightness-4",
        "command_topic":  _t("dim_level/set"),
        "state_topic":    _t("state"),
        "value_template": "{{ value_json.dim_level }}",
        "min":            dim_rules.LEVEL_MIN,
        "max":            dim_rules.LEVEL_MAX,
        "step":           1,
        "mode":           "slider",
    })

    return out


def _publish_discovery():
    for topic, payload in _discovery_payloads():
        _client.publish(topic, json.dumps(payload), qos=1, retain=True)
    logger.info("MQTT discovery published (%d entities)", len(_discovery_payloads()))
    _timing("publish_discovery", _client,
            f"http://{_local_ip}:8080/overview" if _local_ip else None)


def _timing(hook, *args, **kwargs):
    """Call a timing_mqtt hook; log and carry on if it fails."""
    if timing_mqtt is None or _client is None or not _connected.is_set():
        return
    try:
        getattr(timing_mqtt, hook)(*args, **kwargs)
    except Exception as e:
        logger.warning("Timing MQTT %s failed: %s", hook, e)


# ── Command handling ──────────────────────────────────────────────────────────

def _handle_command(topic, payload):
    """Map an incoming /set message to the same calls the web API uses."""
    cfg_disp = config.get("display", {}) or {}
    base     = _mqtt_cfg()["base_topic"]
    sub      = topic[len(base) + 1:] if topic.startswith(base + "/") else topic
    value    = payload.strip()
    upper    = value.upper()

    if sub == "power/set":
        if upper in ("ON", "OFF"):
            display.send_command("on" if upper == "ON" else "off")

    elif sub == "brightness/set":
        try:
            b = max(0, min(15, int(float(value))))
        except ValueError:
            logger.warning("MQTT: bad brightness %r", value)
            return
        display.send_command("set_brightness", brightness=b, source="ha")

    elif sub == "rotation/set":
        if upper in ("ON", "OFF"):
            display.send_command("start" if upper == "ON" else "stop")

    elif sub.startswith("page/") and sub.endswith("/set"):
        page = sub[len("page/"):-len("/set")]
        if page not in display.ALL_PAGES or upper not in ("ON", "OFF"):
            return
        current = set(cfg_disp.get("pages_enabled", display.ALL_PAGES))
        if upper == "ON":
            current.add(page)
        else:
            current.discard(page)
        new_pages = [p for p in display.ALL_PAGES if p in current]  # standard order
        if not new_pages:
            logger.info("MQTT: refused to disable last page %s", page)
            time.sleep(0.2)
            _publish_state(force=True)   # flip the HA switch back on
            return
        config.save({"display": {"pages_enabled": new_pages}})
        # display.py tracks the held page by index, so removing an earlier
        # page would shift what's shown. When halted, re-select the held page.
        if cfg_disp.get("mode", "rotate") == "lock":
            held = cfg_disp.get("locked_page", "TIME")
            if held in new_pages:
                time.sleep(0.1)          # let the display loop pick up the new list
                display.send_command("set_page", page=held)

    elif sub == "current_page/set":
        page = value.upper()
        active = [p for p in cfg_disp.get("pages_enabled", display.ALL_PAGES)
                  if p in display.ALL_PAGES]
        if page not in active:
            logger.info("MQTT: page %s not in rotation — ignored", page)
            time.sleep(0.2)
            _publish_state(force=True)   # put the HA select back
            return
        display.send_command("set_page", page=page)
        if cfg_disp.get("mode", "rotate") == "lock":
            config.save({"display": {"locked_page": page}})  # survive a restart

    elif sub == "interval/set":
        try:
            secs = max(INTERVAL_MIN, min(INTERVAL_MAX, int(float(value))))
        except ValueError:
            logger.warning("MQTT: bad interval %r", value)
            return
        config.save({"display": {"rotate_interval_seconds": secs}})

    elif sub == "dim_enabled/set":
        on = dim_rules.parse_switch(value)
        if on is None:
            return _reject("dim_enabled", value)
        display.send_command("set_dim_enabled", on=on)

    elif sub in ("dim_start/set", "dim_end/set"):
        key = sub[:-len("/set")]
        t = dim_rules.parse_time(value)
        if t is None:
            return _reject(key, value)
        config.save({"display": {key: t}})

    elif sub == "dim_level/set":
        n = dim_rules.parse_level(value)
        if n is None:
            return _reject("dim_level", value)
        config.save({"display": {"dim_brightness": n}})

    else:
        logger.debug("MQTT: unhandled topic %s", topic)


def _reject(what, value):
    """Ignore an invalid value and put HA's control back to the real setting."""
    logger.warning("MQTT: bad %s %r ignored", what, value)
    time.sleep(0.2)
    _publish_state(force=True)


# ── paho callbacks ────────────────────────────────────────────────────────────

def _on_connect(client, userdata, flags, reason_code, properties):
    global _local_ip, _last_state
    if reason_code.is_failure:
        logger.error("MQTT connect failed: %s", reason_code)
        return
    try:
        _local_ip = client.socket().getsockname()[0]
    except Exception:
        _local_ip = None

    logger.info("MQTT connected to broker (local address %s)", _local_ip)
    _connected.set()

    base   = _mqtt_cfg()["base_topic"]
    prefix = _mqtt_cfg()["discovery_prefix"]
    client.publish(_t("availability"), "online", qos=1, retain=True)
    client.subscribe([
        (f"{base}/power/set", 1),
        (f"{base}/brightness/set", 1),
        (f"{base}/rotation/set", 1),
        (f"{base}/page/+/set", 1),
        (f"{base}/current_page/set", 1),
        (f"{base}/interval/set", 1),
        (f"{base}/dim_enabled/set", 1),
        (f"{base}/dim_start/set", 1),
        (f"{base}/dim_end/set", 1),
        (f"{base}/dim_level/set", 1),
        (f"{prefix}/status", 1),       # HA birth message — re-announce on HA restart
    ])
    _publish_discovery()
    _last_state = None
    _publish_state(force=True)


def _on_disconnect(client, userdata, flags, reason_code, properties):
    _connected.clear()
    if not _stop_event.is_set():
        logger.warning("MQTT disconnected (%s) — will retry", reason_code)


def _on_message(client, userdata, msg):
    try:
        payload = msg.payload.decode("utf-8", errors="replace")
        prefix  = _mqtt_cfg()["discovery_prefix"]
        if msg.topic == f"{prefix}/status":
            if payload.strip().lower() == "online":
                logger.info("Home Assistant came online — re-sending discovery")
                _publish_discovery()
                _publish_state(force=True)
                _timing("tick", client, force=True)
            return
        logger.info("MQTT command: %s = %s", msg.topic, payload)
        _handle_command(msg.topic, payload)
        time.sleep(0.15)                 # let the display thread apply it
        _publish_state()
    except Exception as e:
        logger.exception("MQTT message handling error: %s", e)


# ── Main thread ───────────────────────────────────────────────────────────────

def _run():
    global _client
    import paho.mqtt.client as mqtt

    cfg = _mqtt_cfg()
    username, password = _load_secrets()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="powerpi-display")
    if username:
        client.username_pw_set(username, password)
    client.will_set(_t("availability"), "offline", qos=1, retain=True)
    client.on_connect    = _on_connect
    client.on_disconnect = _on_disconnect
    client.on_message    = _on_message
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    _client = client

    logger.info("MQTT connecting to %s:%s as %s",
                cfg["host"], cfg["port"], username or "(anonymous)")
    client.connect_async(cfg["host"], int(cfg["port"]), keepalive=30)
    client.loop_start()

    while not _stop_event.is_set():
        try:
            _publish_state()
        except Exception as e:
            logger.warning("MQTT state publish error: %s", e)
        _timing("tick", client)
        _stop_event.wait(PUBLISH_INTERVAL)

    # Clean shutdown
    try:
        if _connected.is_set():
            client.publish(_t("availability"), "offline", qos=1, retain=True).wait_for_publish(2)
        client.disconnect()
    except Exception:
        pass
    client.loop_stop()
    logger.info("MQTT bridge stopped")


# ── Public start/stop ─────────────────────────────────────────────────────────

def is_running():
    return _thread is not None and _thread.is_alive()


def start():
    """Start the MQTT bridge thread if enabled and configured."""
    global _thread

    if is_running():
        logger.warning("MQTT bridge already running")
        return

    cfg = _mqtt_cfg()
    if not cfg.get("enabled", True):
        logger.info("MQTT disabled in config — not starting")
        return
    if not cfg.get("host"):
        logger.info("MQTT host not set in config — not starting")
        return

    try:
        import paho.mqtt.client  # noqa: F401
    except ImportError:
        logger.error("paho-mqtt not installed in venv — MQTT bridge not started")
        return

    _stop_event.clear()
    _thread = threading.Thread(target=_run, name="stratum1-mqtt", daemon=True)
    _thread.start()
    logger.info("MQTT bridge thread started")


def stop():
    """Signal the bridge to publish offline, disconnect, and stop."""
    global _thread
    if _thread and _thread.is_alive():
        _stop_event.set()
        _thread.join(timeout=5)
    _thread = None
