import json
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from control_room import ControlRoom, PlaybackHistory


class HistoryTests(unittest.TestCase):
    def details(self, **changes):
        return {
            "key": "|2026-12-24|09:00:00|tt1234567", "title": "Movie", "kind": "movie",
            "durationSeconds": 120, "remainingSeconds": 120, "startedAt": time.time(),
            "expectedEndAt": time.time() + 120, "offsetSeconds": 0, **changes,
        }

    def test_completion_and_early_error_or_unknown_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            history = PlaybackHistory(Path(directory) / "history.json")
            for result, elapsed, reason, duration, status in (
                (0, 120, None, 120, "review"),
                (0, 10, None, 120, "review"),
                (1, 120, None, 120, "review"),
                (0, 120, "Stopped by operator", 120, "review"),
                (0, 120, None, None, "review"),
            ):
                details = self.details(remainingSeconds=duration)
                history.started(details)
                history.ended(result, elapsed, reason)
                self.assertEqual(history.shows[details["key"]]["status"], status)
                self.assertIsNone(history.current)

    def test_restart_retains_completed_shows_and_flags_unfinished(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            history = PlaybackHistory(path)
            first = self.details()
            second = self.details(key="|2026-12-24|12:00:00|tt7654321")
            history.started(first)
            history.ended(0, 120, None)
            history.started(second)
            history.save()
            restored = PlaybackHistory(path)
            self.assertEqual(restored.shows[first["key"]]["status"], "review")
            self.assertEqual(restored.shows[second["key"]]["status"], "review")
            self.assertIsNone(restored.current)

    def test_snapshot_lists_entire_local_day_and_keeps_overnight_current(self):
        with tempfile.TemporaryDirectory() as directory:
            history = PlaybackHistory(Path(directory) / "history.json")
            now = 1798156800  # 2026-12-24 19:00 in New York.
            history.started(self.details(title="Overnight", startedAt=now - 100))
            schedule = {"timezone": "America/New_York", "shows": [
                {"date": "2026-12-24", "startTime": "09:00:00", "libraryId": "tt1234567",
                 "title": "Movie", "runtimeMin": 120},
                {"date": "2026-12-25", "startTime": "09:00:00", "title": "Tomorrow"},
            ]}
            state = history.snapshot(schedule, now, "running", now)
            self.assertEqual(len(state["entries"]), 1)
            self.assertEqual(state["entries"][0]["status"], "playing")
            self.assertEqual(state["current"]["title"], "Overnight")
            self.assertEqual(state["scheduleScope"], "movies_only")
            feed = {"date": "2026-12-24", "closure": {"type": "closed"}, "entries": [
                {"startDate": "2026-12-24", "startTime": "09:00:00", "libraryId": "tt1234567",
                 "title": "Movie", "runtimeMin": 120, "type": "movie"},
                {"startDate": "2026-12-24", "startTime": "14:00:00", "title": "Live event",
                 "type": "live", "runtimeMin": None},
            ]}
            state = history.snapshot(schedule, now, "schedule_stale", now, feed, now, True)
            self.assertEqual(state["scheduleScope"], "all")
            self.assertEqual(len(state["entries"]), 2)
            self.assertTrue(state["entries"][1]["blocked"])
            self.assertTrue(state["scheduleStale"])
            self.assertIsNone(state["entries"][1]["durationSeconds"])

    def test_recovery_keeps_first_start_but_uses_remaining_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            history = PlaybackHistory(Path(directory) / "history.json")
            first = self.details()
            history.started(first)
            history.ended(1, 30, None)
            history.started(self.details(startedAt=first["startedAt"] + 40,
                                         offsetSeconds=30, remainingSeconds=90))
            history.ended(0, 90, None)
            record = history.shows[first["key"]]
            self.assertEqual(record["firstStartedAt"], first["startedAt"])
            self.assertEqual(record["status"], "review")


class WriterTests(unittest.TestCase):
    def test_feed_uses_token_and_keeps_stale_data_after_failure(self):
        dashboard = ControlRoom({"control_room_enabled": False})
        dashboard.config = {"control_room_url": "https://example.test/control-room",
                            "player_sync_token": "private-token", "schedule_timeout_seconds": 5}
        payload = {"date": "2026-12-24", "timezone": "America/New_York", "closure": None,
                   "entries": [], "previousDay": {"date": "2026-12-23", "entries": []}}
        with patch("control_room.urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as open_url:
            dashboard._fetch_once()
            request = open_url.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer private-token")
            self.assertEqual(dashboard.feed[0], payload)
            self.assertFalse(dashboard.feed[2])
        with self.assertLogs(level="WARNING"), patch("control_room.urlopen", side_effect=OSError("offline")):
            dashboard._fetch_once()
        self.assertEqual(dashboard.feed[0], payload)
        self.assertTrue(dashboard.feed[2])

    def test_background_writer_preserves_history_and_never_blocks_playback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "control_room_enabled": True, "control_room_history_file": str(root / "history.json"),
                "control_room_state_file": str(root / "status.json"),
                "control_room_executable": "/fake/dashboard", "control_room_display_name": "Control",
            }
            entered, release = threading.Event(), threading.Event()
            original_save = PlaybackHistory.save

            def blocked_save(history):
                entered.set()
                release.wait(5)
                original_save(history)

            viewer = Mock()
            viewer.poll.return_value = None
            with patch("control_room.ControlRoom._fetch"), \
                 patch("control_room.PlaybackHistory.save", blocked_save), \
                 patch("control_room.subprocess.Popen", return_value=viewer):
                dashboard = ControlRoom(config)
                try:
                    dashboard.started("|key", "Test Movie", "movie", 120, 30)
                    self.assertTrue(entered.wait(2))
                    dashboard.ended(0, 90)
                    dashboard.publish({"shows": []}, time.time(), "running")
                finally:
                    release.set()
                    dashboard.close()
                self.assertFalse(dashboard.thread.is_alive())
                history = json.loads((root / "history.json").read_text())
                record = history["shows"]["|key"]
                self.assertEqual(record["status"], "review")
                self.assertEqual(record["expectedEndAt"], record["startedAt"] + 90)
                self.assertEqual(json.loads((root / "status.json").read_text())["playerStatus"], "stopped")
                viewer.terminate.assert_called_once()

    def test_corrupt_history_is_reported_without_starting_window(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            path.write_text("invalid json")
            with self.assertLogs(level="ERROR"), patch("control_room.ControlRoom._fetch"), \
                 patch("control_room.subprocess.Popen") as popen:
                dashboard = ControlRoom({"control_room_enabled": True,
                                         "control_room_history_file": str(path)})
                dashboard.thread.join(timeout=2)
            popen.assert_not_called()
            self.assertEqual(path.read_text(), "invalid json")


if __name__ == "__main__":
    unittest.main()
