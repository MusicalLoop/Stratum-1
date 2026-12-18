"""
Tests for app/timing_mqtt.py state building and discovery (needs the app's
imports, so run with the project venv on PowerPi):
    cd /opt/stratum1-dashboard && venv/bin/python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

try:
    import timing_mqtt
    import timing_status
except ImportError as e:            # pragma: no cover - only without the venv
    timing_mqtt = None
    _why = str(e)

NOW = 1_800_000_000.0


def snap(**over):
    s = {
        "cycle_time": NOW - 4, "errors": [], "pps_state": "best",
        "pps_offset_mean_ns": -12.345, "jitter_ns": 612.7, "stratum": 1,
        "reference": "PPS", "fix_mode": 3, "fix_mode_name": "3D",
        "sats_used": 16, "sats_visible": 23, "sats_used_mean": 15.5,
        "dispersion_mean_us": 11.0, "cpu_temp_c": 47.25, "disk_pct": 31.04,
        "cpu_temp_mean_c": 47.0, "disk_mean_pct": 31.0, "now": NOW,
    }
    s.update(over)
    return s


def fake_config(values):
    return lambda key, default=None: values.get(key, default)


@unittest.skipIf(timing_mqtt is None, "app modules not importable here")
class BuildState(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(timing_mqtt.config, "get",
                              fake_config({"offset_display_unit": "us",
                                           "offset_warning_ns": 125}))
        p.start()
        self.addCleanup(p.stop)

    def test_healthy_values_in_ns_even_when_display_unit_is_us(self):
        st = timing_mqtt.build_state(snap())
        self.assertEqual(st["pps_offset_ns"], -12.3)
        self.assertEqual(st["jitter_ns"], 613)
        self.assertEqual(st["satellites"], "16 of 23")
        self.assertEqual(st["fix"], "3D")
        self.assertEqual(st["stratum"], 1)
        self.assertEqual(st["reference"], "PPS")
        self.assertEqual(st["cpu_temp_c"], 47.2)
        self.assertEqual(st["disk_used_pct"], 31.0)
        self.assertEqual(st["status"], "green")

    def test_stale_readings_are_blanked_and_red(self):
        st = timing_mqtt.build_state(snap(cycle_time=NOW - 120))
        self.assertEqual(st["status"], "red")
        for k in ("pps_offset_ns", "jitter_ns", "sats_used", "satellites", "fix",
                  "cpu_temp_c", "disk_used_pct", "stratum"):
            self.assertIsNone(st[k], k)

    def test_chrony_error_blanks_chrony_values_only(self):
        st = timing_mqtt.build_state(snap(errors=["chrony: tracking: timeout"]))
        self.assertEqual(st["status"], "red")
        self.assertIsNone(st["pps_offset_ns"])
        self.assertIsNone(st["jitter_ns"])
        self.assertEqual(st["satellites"], "16 of 23")

    def test_gnss_error_blanks_gps_values(self):
        st = timing_mqtt.build_state(snap(errors=["gnss: gpsd timeout"]))
        self.assertEqual(st["status"], "red")
        self.assertIsNone(st["satellites"])
        self.assertIsNone(st["fix"])

    def test_no_fix_text(self):
        st = timing_mqtt.build_state(snap(fix_mode=1, fix_mode_name="NO FIX"))
        self.assertEqual(st["fix"], "No fix")
        self.assertEqual(st["status"], "red")

    def test_reason_is_truncated_for_ha(self):
        st = timing_mqtt.build_state(snap(pps_state="x" * 400))
        self.assertEqual(st["status"], "red")
        self.assertLessEqual(len(st["status_reason"]), 255)


@unittest.skipIf(timing_mqtt is None, "app modules not importable here")
class Discovery(unittest.TestCase):
    def test_payloads(self):
        out = timing_mqtt.discovery_payloads("homeassistant", "stratum1/display/availability")
        by_id = {p["unique_id"]: p for _, p in out}
        self.assertEqual(len(out), 12)
        for topic, p in out:
            self.assertTrue(topic.startswith("homeassistant/sensor/powerpi_timing/"))
            self.assertEqual(p["device"]["name"], "PowerPi Timing")
            self.assertEqual(p["availability_topic"], "stratum1/display/availability")
            self.assertEqual(p["expire_after"], timing_mqtt.EXPIRE_AFTER)
        self.assertEqual(by_id["powerpi_timing_pps_offset"]["unit_of_measurement"], "ns")
        self.assertEqual(by_id["powerpi_timing_pps_offset"]["state_class"], "measurement")
        self.assertEqual(by_id["powerpi_timing_cpu_temperature"]["device_class"], "temperature")
        self.assertEqual(by_id["powerpi_timing_status"]["options"], ["green", "amber", "red"])


if __name__ == "__main__":
    unittest.main()
