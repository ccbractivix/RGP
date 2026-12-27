import importlib.util
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo


spec = importlib.util.spec_from_file_location("scheduled_test", Path(__file__).with_name("scheduled-test.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ScheduledTestTests(unittest.TestCase):
    def test_start_requires_live_service_stopped_and_correct_schedule(self):
        zone = ZoneInfo("America/New_York")
        now = datetime(2026, 12, 27, 8, 55, tzinfo=zone)
        schedule = {"timezone": "America/New_York", "shows": [
            {"date": "2026-12-27", "startTime": "09:00:00",
             "libraryId": "tt29355505", "blockedByClosure": False},
        ]}
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(module, "datetime") as clock, \
             patch.object(module.player, "load_config", return_value={"schedule_url": "test"}), \
             patch.object(module.player, "fetch_json", return_value=schedule), \
             patch.object(module.player, "active_show", return_value=None), \
             patch.object(module.subprocess, "run") as run, \
             patch.object(module.os, "execv") as execute:
            local = Mock()
            local.astimezone.return_value.utcoffset.return_value = now.utcoffset()
            clock.now.side_effect = lambda *args: now if args else local
            run.side_effect = [
                subprocess.CompletedProcess([], 0),
                subprocess.CompletedProcess([], 1),
                subprocess.CompletedProcess([], 1),
            ]
            module.start(Path(temp), "2026-12-27")
            execute.assert_called_once()
            execute.reset_mock()
            run.side_effect = [subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 0)]
            with self.assertRaisesRegex(ValueError, "Live player"):
                module.start(Path(temp), "2026-12-27")
            execute.assert_not_called()
            run.side_effect = [
                subprocess.CompletedProcess([], 0),
                subprocess.CompletedProcess([], 1),
                subprocess.CompletedProcess([], 1),
            ]
            schedule["shows"][0]["blockedByClosure"] = True
            with self.assertRaisesRegex(ValueError, "schedule changed"):
                module.start(Path(temp), "2026-12-27")
            execute.assert_not_called()

    def test_start_outside_window_is_rejected(self):
        with patch.object(module, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 27, 9, 0,
                                              tzinfo=ZoneInfo("America/New_York"))
            with self.assertRaisesRegex(ValueError, "outside"):
                module.start(Path("/test"), "2026-12-27")


if __name__ == "__main__":
    unittest.main()
