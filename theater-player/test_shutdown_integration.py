import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import theater_player as player


class Clock:
    def __init__(self):
        self.elapsed = 0

    def monotonic(self):
        return 1000 + self.elapsed

    def time(self):
        return 1798320000 + self.elapsed

    def sleep(self, _seconds):
        self.elapsed += 100
        if self.elapsed > 700:
            raise SystemExit


class ShutdownIntegrationTests(unittest.TestCase):
    def run_session(self, result, observed, schedule_allowed=True, changed=False, power_error=False,
                    other_vlc=False):
        clock = Clock()
        show = {"date": "2026-12-26", "startTime": "20:00:00", "libraryId": "tt1234567",
                "title": "Movie", "runtimeMin": 120, "blockedByClosure": False}
        schedule = {"timezone": "America/New_York", "futureDays": 6, "shows": [show]}
        key = player.show_key(show)
        feed = json.dumps(schedule, sort_keys=True).encode()
        fetched = {**schedule, "shows": []} if changed else schedule

        class Worker:
            request = None
            plan = None
            allow_preparation = False

            @property
            def snapshot(self):
                return player.WorkerSnapshot(feed, clock.monotonic(), b"{}", True)

        class Controller:
            def __init__(self, _config):
                self.process = None
                self.observed_movie = observed
            def play(self, *_args):
                self.process = Mock(pid=1234, returncode=result)
                self.process.poll.return_value = result
            def close_clip(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "movie_folder": str(root), "actual_end_times_file": str(root / "ends.json"),
                "schedule_max_age_seconds": 30, "poll_seconds": 1,
                "schedule_url": "test", "schedule_timeout_seconds": 1,
                "experimental_shutdown_enabled": True,
            }
            dashboard = Mock()
            with patch.object(player, "time", clock), \
                 patch.object(player, "check_config"), \
                 patch.object(player, "VlcController", Controller), \
                 patch.object(player, "PlaybackOverlay"), \
                 patch.object(player.signal, "signal"), \
                 patch.object(player, "active_show", return_value=show), \
                 patch.object(player, "find_playback_source",
                              return_value=player.PlaybackSource(root / "movie.mkv")), \
                 patch.object(player, "fetch_json", return_value=fetched), \
                 patch.object(player, "read_power_schedule",
                              side_effect=OSError("pmset unavailable") if power_error else None,
                              return_value="power"), \
                 patch.object(player, "other_vlc_running", return_value=other_vlc), \
                 patch.object(player, "check_shutdown",
                              return_value=(schedule_allowed, "policy denied")) as check, \
                 patch.object(player, "request_power_off", side_effect=SystemExit) as power:
                with self.assertRaises(SystemExit):
                    player.run_player_loop(config, root / "state.json", Worker(), dashboard, None)
            state = json.loads((root / "state.json").read_text())
            return power.call_count, check.call_count, clock.elapsed, state, key

    def test_verified_movie_waits_five_minutes_then_requests_shutdown(self):
        powers, checks, elapsed, state, key = self.run_session(0, True)
        self.assertEqual(powers, 1)
        self.assertEqual(checks, 1)
        self.assertGreaterEqual(elapsed, 400)
        self.assertEqual(state["key"], key)

    def test_unobserved_or_interrupted_movie_never_requests_shutdown(self):
        for result, observed in ((0, False), (2, True), (3, True)):
            with self.subTest(result=result, observed=observed):
                powers, checks, _, state, _ = self.run_session(result, observed)
                self.assertEqual((powers, checks), (0, 0))
                if result == 2:
                    self.assertEqual(state["status"], "cancelled")

    def test_policy_denial_never_requests_shutdown(self):
        powers, checks, _, _, _ = self.run_session(0, True, False)
        self.assertEqual(powers, 0)
        self.assertGreater(checks, 0)

    def test_changed_schedule_or_unreadable_power_schedule_never_requests_shutdown(self):
        for kwargs in ({"changed": True}, {"power_error": True}):
            with self.subTest(kwargs=kwargs):
                powers, checks, _, _, _ = self.run_session(0, True, **kwargs)
                self.assertEqual((powers, checks), (0, 0))

    def test_other_vlc_process_prevents_shutdown(self):
        powers, checks, _, _, _ = self.run_session(0, True, other_vlc=True)
        self.assertEqual(powers, 0)
        self.assertGreater(checks, 0)


if __name__ == "__main__":
    unittest.main()
