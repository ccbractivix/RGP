import os
import time
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from shutdown_runtime import (check_shutdown, next_daily_power_on, other_vlc_running,
                              read_power_schedule, request_power_off)


class ShutdownRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        self.addCleanup(self.restore_timezone)
        self.zone = ZoneInfo("America/New_York")
        self.now = datetime(2026, 12, 26, 22, tzinfo=self.zone).timestamp()
        self.pmset = "Repeating power events:\n  wakepoweron at 8:30AM every day\nScheduled power events:\n"
        self.key = "|2026-12-26|20:00:00|tt1234567"
        self.show = {"date": "2026-12-26", "startTime": "20:00:00",
                     "libraryId": "tt1234567", "blockedByClosure": False}
        self.schedule = {"timezone": "America/New_York", "futureDays": 6, "shows": [self.show]}

    def restore_timezone(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def test_daily_power_on_and_safe_schedule(self):
        wake = next_daily_power_on(self.pmset, self.now, "America/New_York")
        self.assertEqual(datetime.fromtimestamp(wake, self.zone),
                         datetime(2026, 12, 27, 8, 30, tzinfo=self.zone))
        self.assertTrue(check_shutdown(self.schedule, self.key, self.now, self.pmset)[0])

    def test_missing_ambiguous_or_wake_only_power_schedule_blocks(self):
        for value in ("", "Repeating power events:\n wake at 8:30AM every day\n",
                      self.pmset.replace("every day", "weekdays only"),
                      self.pmset.replace("8:30AM", "18:90AM"),
                      self.pmset.replace("Scheduled power events:", "  poweron at 9:30AM every day")):
            with self.subTest(value=value):
                self.assertFalse(check_shutdown(self.schedule, self.key, self.now, value)[0])

    def test_next_show_requires_thirty_minutes_after_power_on(self):
        next_show = {**self.show, "date": "2026-12-27", "startTime": "08:59:00",
                     "libraryId": "tt7654321"}
        schedule = {**self.schedule, "shows": [self.show, next_show]}
        self.assertFalse(check_shutdown(schedule, self.key, self.now, self.pmset)[0])
        next_show["startTime"] = "09:00:00"
        self.assertTrue(check_shutdown(schedule, self.key, self.now, self.pmset)[0])

    def test_wrong_mac_timezone_blocks(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.assertFalse(check_shutdown(self.schedule, self.key, self.now, self.pmset)[0])

    def test_system_commands_are_fixed_and_bounded(self):
        with patch("shutdown_runtime.subprocess.run") as run:
            run.return_value.stdout = self.pmset
            self.assertEqual(read_power_schedule(), self.pmset)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/pmset", "-g", "sched"])
            request_power_off()
            self.assertEqual(run.call_args.args[0],
                             ["/usr/bin/osascript", "-e", 'tell application "System Events" to shut down'])
            self.assertTrue(run.call_args.kwargs["check"])
            self.assertEqual(run.call_args.kwargs["timeout"], 15)

    def test_other_vlc_or_failed_process_check_blocks(self):
        with patch("shutdown_runtime.subprocess.run") as run:
            run.return_value.returncode = 0
            self.assertTrue(other_vlc_running())
            run.return_value.returncode = 1
            self.assertFalse(other_vlc_running())
            run.return_value.returncode = 2
            with self.assertRaises(OSError):
                other_vlc_running()


if __name__ == "__main__":
    unittest.main()
