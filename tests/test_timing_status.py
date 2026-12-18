"""
Unit tests for app/timing_status.py (stdlib unittest, no extra packages).

Run on PowerPi with the project venv:
    cd /opt/stratum1-dashboard && venv/bin/python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

from timing_status import evaluate, GREEN, AMBER, RED, STALE_AFTER_S  # noqa: E402

NOW = 1_800_000_000.0

THRESH = {
    "offset_warning_ns": 125, "offset_critical_ns": 500,
    "dispersion_warning_us": 15,
    "min_satellites_warning": 4, "min_satellites_critical": 3,
    "cpu_temp_warning_c": 70, "cpu_temp_critical_c": 80,
    "disk_warning_pct": 80, "disk_critical_pct": 90,
}


def healthy(**over):
    s = {
        "cycle_time": NOW - 5,
        "errors": [],
        "pps_state": "best",
        "pps_offset_mean_ns": 11.0,
        "jitter_ns": 600.0,
        "stratum": 1,
        "fix_mode": 3,
        "sats_used_mean": 14.0,
        "dispersion_mean_us": 11.0,
        "cpu_temp_mean_c": 47.0,
        "disk_mean_pct": 30.0,
    }
    s.update(over)
    return s


class Healthy(unittest.TestCase):
    def test_green(self):
        st, reason = evaluate(healthy(), THRESH, NOW)
        self.assertEqual(st, GREEN)
        self.assertIn("stratum 1", reason)

    def test_negative_offset_inside_limits_is_green(self):
        self.assertEqual(evaluate(healthy(pps_offset_mean_ns=-124.9), THRESH, NOW)[0], GREEN)

    def test_jitter_limits_ignored_unless_given(self):
        self.assertEqual(evaluate(healthy(jitter_ns=5000), THRESH, NOW)[0], GREEN)


class RedRules(unittest.TestCase):
    def check(self, text, **over):
        st, reason = evaluate(healthy(**over), THRESH, NOW)
        self.assertEqual(st, RED, reason)
        self.assertIn(text, reason)

    def test_pps_not_best(self):
        self.check("not chrony's selected source (state: combined)", pps_state="combined")

    def test_pps_missing(self):
        self.check("No PPS source", pps_state=None)

    def test_stratum_not_1(self):
        self.check("Stratum is 2", stratum=2)

    def test_no_fix(self):
        self.check("No GPS fix", fix_mode=1)

    def test_fix_mode_zero(self):
        self.check("No GPS fix", fix_mode=0)

    def test_stale(self):
        self.check("old", cycle_time=NOW - STALE_AFTER_S - 1)

    def test_exactly_60s_not_stale(self):
        self.assertEqual(evaluate(healthy(cycle_time=NOW - STALE_AFTER_S), THRESH, NOW)[0], GREEN)

    def test_chrony_error_even_if_fresh(self):
        # cycle_time updates even when a collector fails
        self.check("Chrony collector error", errors=["chrony: tracking: timeout"])

    def test_gnss_error_even_if_fresh(self):
        self.check("GPS collector error", errors=["gnss: gpsd timeout"])

    def test_offset_critical_positive(self):
        self.check("500 ns limit", pps_offset_mean_ns=500.0)

    def test_offset_critical_negative(self):
        self.check("limit", pps_offset_mean_ns=-750.0)

    def test_sats_critical(self):
        self.check("Only 3 satellites", sats_used_mean=3)

    def test_temp_critical(self):
        self.check("CPU temperature", cpu_temp_mean_c=80.0)

    def test_disk_critical(self):
        self.check("Disk 95% full", disk_mean_pct=95.0)

    def test_jitter_critical_when_given(self):
        st, reason = evaluate(healthy(jitter_ns=250), dict(THRESH, jitter_critical_ns=200,
                                                          jitter_warning_ns=50), NOW)
        self.assertEqual(st, RED)
        self.assertIn("Jitter", reason)


class AmberRules(unittest.TestCase):
    def check(self, text, **over):
        st, reason = evaluate(healthy(**over), THRESH, NOW)
        self.assertEqual(st, AMBER, reason)
        self.assertIn(text, reason)

    def test_2d_fix(self):
        self.check("2D fix only", fix_mode=2)

    def test_system_collector_error(self):
        self.check("System collector error", errors=["system: psutil failed"])

    def test_other_poller_error(self):
        self.check("Poller error: db write", errors=["db write: locked"])

    def test_offset_warning(self):
        self.check("warning level", pps_offset_mean_ns=-125.0)

    def test_dispersion_warning(self):
        self.check("Root dispersion", dispersion_mean_us=15.0)

    def test_sats_warning(self):
        self.check("Only 4 satellites", sats_used_mean=4)

    def test_temp_warning(self):
        self.check("CPU temperature", cpu_temp_mean_c=70.0)

    def test_disk_warning(self):
        self.check("Disk 85% full", disk_mean_pct=85.0)

    def test_jitter_warning_when_given(self):
        st, _ = evaluate(healthy(jitter_ns=60), dict(THRESH, jitter_critical_ns=200,
                                                    jitter_warning_ns=50), NOW)
        self.assertEqual(st, AMBER)


class WorstWins(unittest.TestCase):
    def test_red_beats_amber(self):
        st, reason = evaluate(healthy(fix_mode=2, stratum=3), THRESH, NOW)
        self.assertEqual(st, RED)
        self.assertNotIn("2D", reason)   # reason lists only the worst level

    def test_several_reds_listed(self):
        st, reason = evaluate(healthy(stratum=2, pps_state="unusable"), THRESH, NOW)
        self.assertEqual(st, RED)
        self.assertIn("Stratum is 2", reason)
        self.assertIn("state: unusable", reason)


class MissingData(unittest.TestCase):
    def test_empty_snapshot_is_red(self):
        st, reason = evaluate({}, THRESH, NOW)
        self.assertEqual(st, RED)
        self.assertIn("No readings from the poller yet", reason)

    def test_none_snapshot_is_red(self):
        self.assertEqual(evaluate(None, THRESH, NOW)[0], RED)

    def test_missing_each_chrony_or_gps_field_is_red(self):
        for key in ("cycle_time", "pps_state", "pps_offset_mean_ns", "jitter_ns",
                    "stratum", "fix_mode", "sats_used_mean"):
            with self.subTest(key=key):
                self.assertEqual(evaluate(healthy(**{key: None}), THRESH, NOW)[0], RED)

    def test_missing_system_or_dispersion_is_amber_never_green(self):
        for key in ("cpu_temp_mean_c", "disk_mean_pct", "dispersion_mean_us"):
            with self.subTest(key=key):
                self.assertEqual(evaluate(healthy(**{key: None}), THRESH, NOW)[0], AMBER)

    def test_no_thresholds_uses_defaults(self):
        self.assertEqual(evaluate(healthy(), None, NOW)[0], GREEN)


class StaleData(unittest.TestCase):
    def test_stale_overrides_good_values(self):
        st, reason = evaluate(healthy(cycle_time=NOW - 3600), THRESH, NOW)
        self.assertEqual(st, RED)
        self.assertIn("3600 s old", reason)


if __name__ == "__main__":
    unittest.main()
