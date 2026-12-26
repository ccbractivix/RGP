import unittest
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

from shutdown_policy import ShutdownInputs, schedule_allows_shutdown, shutdown_decision


class ShutdownPolicyTests(unittest.TestCase):
    def setUp(self):
        self.ready = ShutdownInputs(
            completion_verified=True, playback_active=False, schedule_fresh=True,
            showing_is_last_for_day=True, pending_show_before_wake=False,
            wake_verified=True, seconds_since_completion=300,
        )

    def test_only_eligible_after_five_minutes(self):
        self.assertFalse(shutdown_decision(replace(self.ready, seconds_since_completion=299.9))[0])
        self.assertTrue(shutdown_decision(self.ready)[0])
        self.assertFalse(shutdown_decision(replace(self.ready, seconds_since_completion=float("nan")))[0])
        self.assertFalse(shutdown_decision(replace(self.ready, completion_verified="yes"))[0])
        self.assertFalse(shutdown_decision(replace(self.ready, seconds_since_completion=None))[0])

    def test_uncertainty_or_future_playback_blocks_shutdown(self):
        for field, value in (
            ("completion_verified", False), ("playback_active", True),
            ("schedule_fresh", False), ("showing_is_last_for_day", False),
            ("pending_show_before_wake", True), ("wake_verified", False),
        ):
            with self.subTest(field=field):
                self.assertFalse(shutdown_decision(replace(self.ready, **{field: value}))[0])

    def test_schedule_guard_handles_overnight_and_wake_buffer(self):
        tz = ZoneInfo("America/New_York")
        stamp = lambda day, hour, minute=0: datetime(2026, 12, day, hour, minute, tzinfo=tz).timestamp()
        target = {"date": "2026-12-25", "startTime": "23:30:00", "libraryId": "tt3850590",
                  "blockedByClosure": False}
        tomorrow = {"date": "2026-12-26", "startTime": "09:00:00", "libraryId": "tt1234567",
                    "blockedByClosure": False}
        schedule = {"timezone": "America/New_York", "futureDays": 6, "shows": [target, tomorrow]}
        key = "|2026-12-25|23:30:00|tt3850590"
        self.assertTrue(schedule_allows_shutdown(schedule, key, stamp(26, 1), stamp(26, 8, 30))[0])
        self.assertFalse(schedule_allows_shutdown(schedule, key, stamp(26, 1), stamp(26, 8, 50))[0])
        self.assertFalse(schedule_allows_shutdown(schedule, key, stamp(26, 9, 1), stamp(26, 10))[0])

    def test_schedule_guard_fails_closed_for_changed_or_invalid_schedules(self):
        now = datetime(2026, 12, 25, 23, 45, tzinfo=ZoneInfo("America/New_York")).timestamp()
        target = {"date": "2026-12-25", "startTime": "23:30:00", "libraryId": "tt3850590",
                  "blockedByClosure": False}
        key = "|2026-12-25|23:30:00|tt3850590"
        base = {"timezone": "America/New_York", "futureDays": 6, "shows": [target]}
        self.assertTrue(schedule_allows_shutdown(base, key, now, now + 3600)[0])
        cases = [
            {**base, "shows": []},
            {**base, "shows": [target, target]},
            {**base, "shows": [{**target, "blockedByClosure": True}]},
            {**base, "shows": [target, {**target, "startTime": "23:50:00", "libraryId": "tt1234567"}]},
            {**base, "shows": [target, {"date": "invalid"}]},
            {**base, "futureDays": 0},
            {**base, "timezone": "Not/AZone"},
        ]
        for schedule in cases:
            with self.subTest(schedule=schedule):
                self.assertFalse(schedule_allows_shutdown(schedule, key, now, now + 3600)[0])
        self.assertFalse(schedule_allows_shutdown(base, key, now, now - 1)[0])

    def test_schedule_guard_rejects_repeated_and_nonexistent_local_times(self):
        zone = ZoneInfo("America/New_York")
        for date, start, now in (
            ("2026-11-01", "01:30:00", datetime(2026, 11, 1, 3, tzinfo=zone)),
            ("2026-03-08", "02:30:00", datetime(2026, 3, 8, 4, tzinfo=zone)),
        ):
            target = {"date": date, "startTime": start, "libraryId": "tt3850590",
                      "blockedByClosure": False}
            schedule = {"timezone": "America/New_York", "futureDays": 6, "shows": [target]}
            key = f"|{date}|{start}|tt3850590"
            self.assertFalse(schedule_allows_shutdown(schedule, key, now.timestamp(),
                                                      now.timestamp() + 3600)[0])


if __name__ == "__main__":
    unittest.main()
