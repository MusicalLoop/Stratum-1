"""
Tests for app/dim_rules.py — night dimming hours, validation and the override
rule. Pure functions, stdlib only:
    cd /opt/stratum1-dashboard && venv/bin/python -m unittest discover -s tests -v
"""
import datetime as dt
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import dim_rules as R  # noqa: E402

D = dt.datetime


def cfg(**over):
    c = {"dim_enabled": True, "dim_start": "21:38", "dim_end": "07:00",
         "dim_brightness": 1, "brightness": 4, "dim_override_at": None}
    c.update(over)
    return c


def apply(c, upd):
    c = dict(c)
    c.update(upd)
    return c


class Validation(unittest.TestCase):
    def test_times_accepted(self):
        for v, want in (("07:00", "07:00"), ("07:00:00", "07:00"), ("23:59:59", "23:59"),
                        ("00:00", "00:00"), (" 21:38 ", "21:38"), ("12:30:15.250000", "12:30")):
            self.assertEqual(R.parse_time(v), want, v)

    def test_times_rejected(self):
        for v in ("7:00", "24:00", "12:60", "", None, 700, "07:00:60", "ab:cd", "07-00",
                  "07:00Z", "07:00:00+01:00", "2026-12-19T07:00:00", "07:0", ["07:00"]):
            self.assertIsNone(R.parse_time(v), repr(v))

    def test_levels(self):
        for v, want in ((0, 0), (15, 15), ("3", 3), ("3.0", 3), (3.0, 3), (" 7 ", 7)):
            self.assertEqual(R.parse_level(v), want, repr(v))
        for v in (16, -1, "16", "-1", "1.5", 1.5, "abc", None, True, False, "nan", "", "inf", [3]):
            self.assertIsNone(R.parse_level(v), repr(v))

    def test_switch(self):
        self.assertIs(R.parse_switch("ON"), True)
        self.assertIs(R.parse_switch(" off "), False)
        for v in ("MAYBE", "", None, 1, "1", "true"):
            self.assertIsNone(R.parse_switch(v), repr(v))
        self.assertIs(R.parse_bool(True), True)
        for v in ("true", 1, None):
            self.assertIsNone(R.parse_bool(v), repr(v))


class Hours(unittest.TestCase):
    def test_same_day_window(self):
        for hm, want in (("07:59", False), ("08:00", True), ("19:59", True), ("20:00", False)):
            h, m = map(int, hm.split(":"))
            self.assertEqual(R.in_window(D(2026, 12, 19, h, m), "08:00", "20:00"), want, hm)

    def test_window_crossing_midnight(self):
        for hm, want in (("21:37", False), ("21:38", True), ("23:59", True), ("00:00", True),
                         ("06:59", True), ("07:00", False), ("12:00", False)):
            h, m = map(int, hm.split(":"))
            self.assertEqual(R.in_window(D(2026, 12, 19, h, m), "21:38", "07:00"), want, hm)

    def test_equal_start_and_end_never_dims(self):
        for start in ("22:00", "00:00"):
            for h in range(24):
                self.assertFalse(R.in_window(D(2026, 12, 19, h, 0), start, start))
        c = cfg(dim_start="22:00", dim_end="22:00")
        self.assertFalse(R.dim_active(c, D(2026, 12, 19, 22, 0)))
        self.assertEqual(R.on_brightness_change(c, D(2026, 12, 19, 22, 0), 0), {})

    def test_period_end(self):
        self.assertEqual(R.period_end(D(2026, 12, 19, 23, 0), "21:38", "07:00"), D(2026, 12, 20, 7, 0))
        self.assertEqual(R.period_end(D(2026, 12, 20, 1, 0), "21:38", "07:00"), D(2026, 12, 20, 7, 0))
        self.assertEqual(R.period_end(D(2026, 12, 19, 9, 0), "08:00", "20:00"), D(2026, 12, 19, 20, 0))
        self.assertIsNone(R.period_end(D(2026, 12, 19, 12, 0), "21:38", "07:00"))

    def test_effective_brightness(self):
        self.assertEqual(R.effective_brightness(cfg(), D(2026, 12, 19, 23, 0)), 1)
        self.assertEqual(R.effective_brightness(cfg(), D(2026, 12, 19, 12, 0)), 4)
        self.assertEqual(R.effective_brightness(cfg(dim_enabled=False), D(2026, 12, 19, 23, 0)), 4)

    def test_bad_hours_in_config_never_dim(self):
        for bad in ("", "7:00", None, "25:00"):
            self.assertFalse(R.dim_active(cfg(dim_start=bad), D(2026, 12, 19, 23, 0)), repr(bad))


class Override(unittest.TestCase):
    NIGHT = D(2026, 12, 19, 23, 0)

    def test_change_during_dim_hours_turns_switch_off(self):
        upd = R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp())
        self.assertEqual(upd, {"dim_enabled": False, "dim_override_at": self.NIGHT.timestamp()})
        c = apply(cfg(brightness=9), upd)
        self.assertEqual(R.effective_brightness(c, self.NIGHT), 9)      # applies at once
        self.assertTrue(R.override_active(c))

    def test_change_outside_dim_hours_leaves_switch(self):
        noon = D(2026, 12, 19, 12, 0)
        self.assertEqual(R.on_brightness_change(cfg(), noon, noon.timestamp()), {})

    def test_change_while_switch_off_by_hand_sets_no_override(self):
        c = cfg(dim_enabled=False)
        self.assertEqual(R.on_brightness_change(c, self.NIGHT, self.NIGHT.timestamp()), {})

    def test_returns_on_when_period_ends(self):
        c = apply(cfg(), R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp()))
        self.assertEqual(R.tick(c, D(2026, 12, 20, 6, 59)), {})
        self.assertEqual(R.tick(c, D(2026, 12, 20, 7, 0)), {"dim_enabled": True, "dim_override_at": None})

    def test_turned_off_by_hand_stays_off(self):
        c = apply(cfg(), R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp()))
        c = apply(c, R.on_switch(c, False))
        self.assertEqual(c["dim_enabled"], False)
        self.assertFalse(R.override_active(c))
        for t in (D(2026, 12, 20, 7, 0), D(2026, 12, 20, 12, 0), D(2026, 12, 20, 23, 0)):
            self.assertEqual(R.tick(c, t), {}, t)

    def test_turned_on_during_dim_hours_dims_and_clears_override(self):
        c = apply(cfg(brightness=9), R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp()))
        c = apply(c, R.on_switch(c, True))
        self.assertTrue(R.dim_active(c, self.NIGHT))
        self.assertEqual(R.effective_brightness(c, self.NIGHT), 1)
        self.assertFalse(R.override_active(c))

    def test_survives_restart(self):
        c = apply(cfg(), R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp()))
        c = json.loads(json.dumps(c))                       # written to and read from config.json
        self.assertEqual(R.tick(c, D(2026, 12, 20, 2, 0)), {})
        self.assertEqual(R.tick(c, D(2026, 12, 20, 7, 0))["dim_enabled"], True)

    def test_powerpi_off_at_end_time(self):
        c = apply(cfg(), R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp()))
        self.assertEqual(R.tick(c, D(2026, 12, 20, 12, 0))["dim_enabled"], True)   # next day
        self.assertEqual(R.tick(c, D(2026, 12, 20, 23, 0))["dim_enabled"], True)   # next night
        self.assertEqual(R.tick(c, D(2026, 12, 25, 3, 0))["dim_enabled"], True)    # days later

    def test_hours_changed_meanwhile(self):
        c = apply(cfg(), R.on_brightness_change(cfg(), self.NIGHT, self.NIGHT.timestamp()))
        later = apply(c, {"dim_end": "08:00"})               # end moved later
        self.assertEqual(R.tick(later, D(2026, 12, 20, 7, 30)), {})
        self.assertEqual(R.tick(later, D(2026, 12, 20, 8, 0))["dim_enabled"], True)
        earlier = apply(c, {"dim_end": "05:00"})             # end moved earlier, now past it
        self.assertEqual(R.tick(earlier, D(2026, 12, 20, 6, 0))["dim_enabled"], True)
        earlier2 = apply(c, {"dim_end": "05:00"})            # still before the new end
        self.assertEqual(R.tick(earlier2, D(2026, 12, 20, 4, 0)), {})
        moved = apply(c, {"dim_start": "23:30"})             # override time no longer in dim hours
        self.assertEqual(R.tick(moved, D(2026, 12, 19, 23, 45))["dim_enabled"], True)
        empty = apply(c, {"dim_start": "07:00", "dim_end": "07:00"})
        self.assertEqual(R.tick(empty, D(2026, 12, 20, 1, 0))["dim_enabled"], True)
        broken = apply(c, {"dim_end": "nonsense"})
        self.assertEqual(R.tick(broken, D(2026, 12, 20, 1, 0))["dim_enabled"], True)

    def test_same_day_hours(self):
        c0 = cfg(dim_start="13:00", dim_end="15:00")
        t = D(2026, 12, 19, 13, 30)
        c = apply(c0, R.on_brightness_change(c0, t, t.timestamp()))
        self.assertEqual(R.tick(c, D(2026, 12, 19, 14, 59)), {})
        self.assertEqual(R.tick(c, D(2026, 12, 19, 15, 0))["dim_enabled"], True)

    def test_switched_on_elsewhere_clears_marker_only(self):
        c = cfg(dim_enabled=True, dim_override_at=self.NIGHT.timestamp())
        self.assertEqual(R.tick(c, D(2026, 12, 20, 1, 0)), {"dim_override_at": None})

    def test_unreadable_marker_ends_override(self):
        for bad in ("x", 1e30, [1]):
            c = cfg(dim_enabled=False, dim_override_at=bad)
            self.assertEqual(R.tick(c, D(2026, 12, 20, 1, 0))["dim_enabled"], True, repr(bad))

    def test_no_override_no_change(self):
        for t in (D(2026, 12, 19, 12, 0), self.NIGHT):
            self.assertEqual(R.tick(cfg(), t), {})
            self.assertEqual(R.tick(cfg(dim_enabled=False), t), {})


@unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
class LocalTimeChanges(unittest.TestCase):
    """Dim hours are PowerPi local time (Europe/London): the clock changes happen
    inside a typical dim period."""

    def setUp(self):
        self.old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/London"
        time.tzset()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old
        time.tzset()

    def _check(self, night, last_dim, end):
        c = apply(cfg(dim_start="22:00", dim_end="07:00"),
                  R.on_brightness_change(cfg(dim_start="22:00", dim_end="07:00"), night, night.timestamp()))
        c = json.loads(json.dumps(c))
        self.assertEqual(R.tick(c, last_dim), {})
        self.assertEqual(R.tick(c, end)["dim_enabled"], True)

    def test_spring_forward(self):            # 28 Mar 2027: 01:00 GMT -> 02:00 BST
        self._check(D(2027, 3, 27, 23, 0), D(2027, 3, 28, 6, 59), D(2027, 3, 28, 7, 0))

    def test_fall_back(self):                 # 25 Oct 2026: 02:00 BST -> 01:00 GMT
        self._check(D(2026, 10, 24, 23, 0), D(2026, 10, 25, 6, 59), D(2026, 10, 25, 7, 0))

    def test_hours_follow_local_time(self):
        summer = dt.datetime.fromtimestamp(dt.datetime(2026, 7, 1, 21, 30, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual((summer.hour, summer.minute), (22, 30))          # BST
        self.assertTrue(R.dim_active(cfg(dim_start="22:00", dim_end="07:00"), summer))


if __name__ == "__main__":
    unittest.main()
