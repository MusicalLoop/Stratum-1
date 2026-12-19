"""
Night dimming through the app: the display loop (no hardware), the MQTT bridge
(Home Assistant) and the web API. Needs the app's packages (flask, paho), so run
with the project venv on PowerPi:
    cd /opt/stratum1-dashboard && venv/bin/python -m unittest discover -s tests -v

Safe to run on the live PowerPi: STRATUM1_DIR is pointed at a temporary folder
before any app module is imported, config is replaced by an in-memory fake,
and nothing talks to the LEDs, MQTT or the network.
"""
import atexit
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="dimtest-")
atexit.register(shutil.rmtree, _TMP, True)
_SAFE = "paths" not in sys.modules            # never point at the live data folder
if _SAFE:
    os.environ["STRATUM1_DIR"] = _TMP
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

try:
    import config
    import display
    import display_mqtt
    from flask import Flask
    from api import display_api
    _why = ""
except ImportError as e:                      # pragma: no cover - only without the venv
    display = None
    _why = str(e)

EXISTING = ["light/display", "number/brightness", "switch/rotation"] + \
    ["switch/page_%s" % p.lower() for p in ("TIME", "SYNC", "SATS", "FIX", "TEMP", "ALT", "QUAL", "DATE")] + \
    ["select/current_page", "number/interval", "binary_sensor/dim_active"]


class FakeConfig:
    """In-memory stand-in for config.get/save (same nested-merge behaviour)."""

    def __init__(self, **disp):
        d = {"enabled": True, "brightness": 4, "mode": "rotate", "rotate_interval_seconds": 8,
             "pages_enabled": ["TIME"], "dim_enabled": True, "dim_start": "21:38",
             "dim_end": "07:00", "dim_brightness": 1, "dim_override_at": None}
        d.update(disp)
        self.data = {"display": d, "mqtt": {"base_topic": "stratum1/display", "discovery_prefix": "homeassistant"}}
        self.saves = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def save(self, updates):
        self.saves.append(json.loads(json.dumps(updates)))
        for k, v in updates.items():
            if isinstance(v, dict) and isinstance(self.data.get(k), dict):
                self.data[k].update(v)
            else:
                self.data[k] = v
        return {k: "ok" for k in updates}

    def patch(self, test):
        for name, val in (("get", self.get), ("save", self.save), ("needs_reload", lambda: False)):
            p = mock.patch.object(config, name, val)
            p.start()
            test.addCleanup(p.stop)

    @property
    def disp(self):
        return self.data["display"]


def at(h, m=0, day=19):
    return dt.datetime(2026, 12, day, h, m)


class Clock:
    """Patch 'now' for display.py's dim helpers."""

    def __init__(self, test, when):
        self.when = when
        real = dt.datetime

        class FakeDT(real):
            @classmethod
            def now(cls, tz=None):
                return self.when
        p = mock.patch.object(display.datetime, "datetime", FakeDT)
        p.start()
        test.addCleanup(p.stop)
        p2 = mock.patch.object(display.time, "time", lambda: self.when.timestamp())
        p2.start()
        test.addCleanup(p2.stop)


@unittest.skipIf(display is None or not _SAFE, "app modules not importable here: %s" % _why)
class DisplayLoop(unittest.TestCase):
    """Runs the real display loop (no hardware) and sends it commands."""

    def setUp(self):
        self.cfg = FakeConfig()
        self.cfg.patch(self)
        p = mock.patch.object(display, "_import_hardware", lambda: (None, None))
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(display._poller, "get_latest", lambda: {})
        p.start(); self.addCleanup(p.stop)
        self.clock = Clock(self, at(23, 0))

    def run_loop(self, *cmds, settle=0.3):
        display._stop_event.clear()
        t = threading.Thread(target=display._display_loop, daemon=True)
        t.start()
        try:
            time.sleep(0.15)
            for c in cmds:
                display._cmd_queue.put(c)
                time.sleep(0.15)
            time.sleep(settle)
            return display.get_state()
        finally:
            display._stop_event.set()
            t.join(2)

    def test_dims_inside_hours(self):
        st = self.run_loop()
        self.assertEqual((st["brightness"], st["dim_active"]), (1, True))

    def test_ha_brightness_during_dim_hours_overrides(self):
        st = self.run_loop({"cmd": "set_brightness", "brightness": 9, "source": "ha"})
        self.assertEqual((st["brightness"], st["dim_active"]), (9, False))
        self.assertEqual(self.cfg.disp["dim_enabled"], False)
        self.assertIsNotNone(self.cfg.disp["dim_override_at"])

    def test_keyboard_up_steps_from_the_dim_level(self):
        st = self.run_loop({"cmd": "brightness_up", "source": "keyboard"})
        self.assertEqual(st["brightness"], 2)                      # 1 -> 2, not 4 -> 5
        self.assertEqual(self.cfg.disp["brightness"], 2)
        self.assertEqual(self.cfg.disp["dim_enabled"], False)

    def test_web_page_brightness_works_as_before(self):
        st = self.run_loop({"cmd": "brightness_up"}, {"cmd": "set_brightness", "brightness": 6})
        self.assertEqual(self.cfg.disp["brightness"], 6)            # normal brightness saved
        self.assertEqual((st["brightness"], self.cfg.disp["dim_enabled"]), (1, True))   # still dimmed

    def test_outside_hours_leaves_switch(self):
        self.clock.when = at(12, 0)
        st = self.run_loop({"cmd": "set_brightness", "brightness": 9, "source": "ha"},
                           {"cmd": "brightness_down", "source": "keyboard"})
        self.assertEqual(st["brightness"], 8)
        self.assertEqual((self.cfg.disp["dim_enabled"], self.cfg.disp["dim_override_at"]), (True, None))

    def test_switch_by_hand(self):
        self.run_loop({"cmd": "set_brightness", "brightness": 9, "source": "ha"},
                      {"cmd": "set_dim_enabled", "on": True})
        self.assertEqual((self.cfg.disp["dim_enabled"], self.cfg.disp["dim_override_at"]), (True, None))
        self.assertEqual(display.get_state()["brightness"], 1)       # dims again at once
        self.run_loop({"cmd": "set_dim_enabled", "on": False})
        self.clock.when = at(7, 0, day=20)
        self.run_loop()
        self.assertEqual(self.cfg.disp["dim_enabled"], False)        # stays off

    def test_override_ends_after_restart_past_end_time(self):
        self.cfg.disp.update(dim_enabled=False, dim_override_at=at(23, 0).timestamp())
        self.clock.when = at(1, 0, day=20)
        self.run_loop()                                              # "restart" in the same period
        self.assertEqual(self.cfg.disp["dim_enabled"], False)
        self.clock.when = at(9, 30, day=20)                          # PowerPi was off at 07:00
        st = self.run_loop()
        self.assertEqual((self.cfg.disp["dim_enabled"], self.cfg.disp["dim_override_at"]), (True, None))
        self.assertEqual(st["brightness"], 4)

    def test_bad_brightness_does_not_stop_the_loop(self):
        st = self.run_loop({"cmd": "set_brightness", "brightness": "abc"},
                           {"cmd": "set_brightness", "brightness": 5, "source": "ha"})
        self.assertTrue(st["running"])
        self.assertEqual(st["brightness"], 5)


@unittest.skipIf(display is None or not _SAFE, "app modules not importable here: %s" % _why)
class MqttBridge(unittest.TestCase):
    def setUp(self):
        self.cfg = FakeConfig()
        self.cfg.patch(self)
        self.sent = []
        p = mock.patch.object(display, "send_command", lambda cmd, **kw: self.sent.append((cmd, kw)))
        p.start(); self.addCleanup(p.stop)
        self.republished = []
        p = mock.patch.object(display_mqtt, "_publish_state", lambda force=False: self.republished.append(force))
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(display_mqtt.time, "sleep", lambda s: None)
        p.start(); self.addCleanup(p.stop)

    def cmd(self, sub, payload):
        display_mqtt._handle_command("stratum1/display/" + sub, payload)

    def test_brightness_is_tagged_as_ha(self):
        self.cmd("brightness/set", "9")
        self.assertEqual(self.sent, [("set_brightness", {"brightness": 9, "source": "ha"})])

    def test_switch(self):
        self.cmd("dim_enabled/set", "OFF")
        self.cmd("dim_enabled/set", "ON")
        self.assertEqual(self.sent, [("set_dim_enabled", {"on": False}), ("set_dim_enabled", {"on": True})])

    def test_times(self):
        self.cmd("dim_start/set", "22:15:00")
        self.cmd("dim_end/set", "06:45")
        self.assertEqual((self.cfg.disp["dim_start"], self.cfg.disp["dim_end"]), ("22:15", "06:45"))

    def test_level(self):
        self.cmd("dim_level/set", "3")
        self.cmd("dim_level/set", "0.0")
        self.assertEqual(self.cfg.disp["dim_brightness"], 0)

    def test_bad_values_are_ignored_and_state_republished(self):
        for sub, v in (("dim_enabled/set", "MAYBE"), ("dim_start/set", "25:00"), ("dim_end/set", ""),
                       ("dim_start/set", "7:00"), ("dim_level/set", "16"), ("dim_level/set", "-1"),
                       ("dim_level/set", "1.5"), ("dim_level/set", "abc")):
            self.cmd(sub, v)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.cfg.saves, [])
        self.assertEqual(self.republished, [True] * 8)
        self.assertEqual((self.cfg.disp["dim_start"], self.cfg.disp["dim_brightness"]), ("21:38", 1))

    def test_state(self):
        with mock.patch.object(display, "get_state", lambda: {"page_name": "TIME", "dim_active": True}):
            st = display_mqtt._build_state()
        self.assertEqual({k: st[k] for k in ("dim_enabled", "dim_start", "dim_end", "dim_level", "dim_override",
                                             "brightness", "dim_active")},
                         {"dim_enabled": "ON", "dim_start": "21:38:00", "dim_end": "07:00:00", "dim_level": 1,
                          "dim_override": "OFF", "brightness": 4, "dim_active": "ON"})

    def test_discovery_keeps_existing_and_adds_four(self):
        found = {}
        for topic, payload in display_mqtt._discovery_payloads():
            parts = topic.split("/")
            found["%s/%s" % (parts[1], parts[3])] = payload
        for key in EXISTING:
            self.assertIn(key, found)
            self.assertEqual(found[key]["unique_id"], "powerpi_display_" + key.split("/")[1])
        new = {k: v for k, v in found.items() if k not in EXISTING}
        self.assertEqual(sorted(new), ["number/dim_level", "switch/dim_enabled", "time/dim_end", "time/dim_start"])
        self.assertEqual({v["name"] for v in new.values()}, {"Dim at night", "Dim starts", "Dim ends", "Dim level"})
        self.assertEqual((new["number/dim_level"]["min"], new["number/dim_level"]["max"]), (0, 15))
        for v in new.values():
            self.assertEqual(v["device"]["identifiers"], ["powerpi_display"])


@unittest.skipIf(display is None or not _SAFE, "app modules not importable here: %s" % _why)
class SettingsPage(unittest.TestCase):
    """POST /api/display/config, as the settings page sends it (all fields every time)."""

    def setUp(self):
        self.cfg = FakeConfig(dim_enabled=False, dim_override_at=1.0)    # an override is running
        self.cfg.patch(self)
        app = Flask(__name__)
        app.register_blueprint(display_api.bp)
        self.client = app.test_client()

    def page(self, **over):
        d = {"enabled": True, "mode": "rotate", "locked_page": "TIME", "rotate_interval_seconds": 8,
             "brightness": 4, "pps_dot_indicator": True, "dim_enabled": False, "dim_start": "21:38",
             "dim_end": "07:00", "dim_brightness": 1, "pages_enabled": ["TIME"]}
        d.update(over)
        return self.client.post("/api/display/config", json=d)

    def test_unchanged_switch_keeps_override(self):
        r = self.page(rotate_interval_seconds=12)
        self.assertEqual(r.status_code, 200)
        self.assertEqual((self.cfg.disp["rotate_interval_seconds"], self.cfg.disp["dim_override_at"]), (12, 1.0))

    def test_switch_changed_on_page_clears_override(self):
        self.page(dim_enabled=True)
        self.assertEqual((self.cfg.disp["dim_enabled"], self.cfg.disp["dim_override_at"]), (True, None))

    def test_page_times_and_levels_still_work(self):
        self.page(dim_start="22:30", dim_end="06:15", dim_brightness=3, brightness=6)
        d = self.cfg.disp
        self.assertEqual((d["dim_start"], d["dim_end"], d["dim_brightness"], d["brightness"]), ("22:30", "06:15", 3, 6))

    def test_bad_times_dropped_rest_saved(self):
        r = self.page(dim_start="", dim_end="25:00", rotate_interval_seconds=20)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sorted(r.get_json()["ignored"]), ["dim_end", "dim_start"])
        d = self.cfg.disp
        self.assertEqual((d["dim_start"], d["dim_end"], d["rotate_interval_seconds"]), ("21:38", "07:00", 20))

    def test_override_marker_cannot_be_posted(self):
        self.page(dim_override_at=None)
        self.assertEqual(self.cfg.disp["dim_override_at"], 1.0)

    def test_get_reports_override(self):
        with mock.patch.object(display, "get_state", lambda: {}):
            j = self.client.get("/api/display").get_json()
        self.assertEqual((j["dim_override"], j["dim_enabled"]), (True, False))


if __name__ == "__main__":
    unittest.main()
