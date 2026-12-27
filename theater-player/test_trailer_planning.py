import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import theater_player as player


TZ = ZoneInfo("America/New_York")


def scheduled(library_id, date, time="20:00:00", **changes):
    show = {
        "id": library_id, "date": date, "startTime": time, "endTime": "22:00:00",
        "runtimeMin": 120, "libraryId": library_id, "title": library_id,
        "blockedByClosure": False, "isHoliday": False,
    }
    show.update(changes)
    return show


class TrailerPlanningTests(unittest.TestCase):
    def test_promotes_only_first_showing_in_run_and_within_holiday_horizon(self):
        target = scheduled("tt0000001", "2026-01-01", "20:00:00")
        repeated = scheduled("tt0000002", "2026-01-01", "17:00:00")
        schedule = {
            "timezone": "America/New_York",
            "shows": [
                target,
                repeated,
                scheduled("tt0000002", "2026-01-02", "20:30:00"),
                scheduled("tt0000003", "2026-01-04", "21:30:00"),
                scheduled("tt0000004", "2026-01-04", "21:31:00"),
                scheduled("tt0000005", "2026-01-05", "20:30:00"),
                scheduled("tt0000006", "2026-01-06", "20:30:00", isHoliday=True),
                scheduled("tt0000007", "2026-01-06", "20:30:00"),
            ],
        }
        now = datetime(2026, 1, 1, 18, 0, tzinfo=TZ)
        ids = {show["libraryId"] for show in player.promotion_targets(schedule, target, now)}
        self.assertEqual(ids, {"tt0000003", "tt0000006"})

    def test_seven_calendar_day_gap_starts_a_new_run(self):
        schedule = {
            "timezone": "America/New_York",
            "shows": [
                scheduled("tt0000001", "2026-03-01", "20:00:00"),
                scheduled("tt0000001", "2026-03-07", "20:00:00"),
                scheduled("tt0000001", "2026-03-14", "20:00:00"),
            ],
        }
        starts = player.first_showings_by_run(schedule)
        self.assertEqual([show["date"] for show in starts], ["2026-03-01", "2026-03-14"])

    def test_lineup_packs_each_trailer_and_welcome_clip_once_without_overrun(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trailers = root / "Trailers"
            welcome = root / "Welcome"
            trailers.mkdir()
            welcome.mkdir()
            trailer = trailers / "[tt0000002] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            welcome_70 = welcome / "welcome-70.mp4"
            welcome_50 = welcome / "welcome-50.mp4"
            welcome_70.write_bytes(b"welcome")
            welcome_50.write_bytes(b"welcome")
            target = scheduled("tt0000001", "2026-01-01", "20:00:00")
            promoted = scheduled("tt0000002", "2026-01-02", "20:30:00")
            schedule = {"timezone": "America/New_York", "shows": [target, promoted]}
            durations = {trailer: 60, welcome_70: 70, welcome_50: 50}
            lineup = player.build_lineup(
                schedule, target, datetime(2026, 1, 1, 19, 30, tzinfo=TZ),
                trailers, welcome, [".mp4"], 180, durations.__getitem__,
            )
            self.assertEqual([clip.path for clip in lineup], [trailer, welcome_50, welcome_70])
            self.assertEqual(sum(clip.duration for clip in lineup), 180)
            self.assertEqual(lineup[0].kind, "trailer")
            self.assertEqual(lineup[0].next_show, promoted)
            repeated = player.build_lineup(
                schedule, target, datetime(2026, 1, 1, 19, 30, tzinfo=TZ),
                trailers, welcome, [".mp4"], 180, durations.__getitem__,
                {str(trailer.resolve())},
            )
            self.assertNotIn(trailer, [clip.path for clip in repeated])

    def test_countdown_and_promo_label_format(self):
        now = datetime(2026, 1, 1, 19, 45, tzinfo=TZ)
        start = datetime(2026, 1, 1, 20, 0, tzinfo=TZ)
        self.assertEqual(player.countdown_label(start, now), "Next movie starts in 15:00")
        self.assertEqual(player.countdown_label(start, start + timedelta(seconds=1)), "Starting soon")
        self.assertEqual(
            player.format_next_show(scheduled("tt0000002", "2026-01-02", "15:15:00"), "America/New_York"),
            "Next Showing: Friday 3:15 PM",
        )
        promoted = scheduled("tt0000002", "2026-01-02", "15:15:00", title="Home Alone",
                             posterUrl="https://example.com/promoted.jpg")
        trailer = player.PromoClip(path=Path("trailer.mp4"), duration=60, kind="trailer",
                                  title="Home Alone", next_show=promoted)
        self.assertEqual(player.promotion_label_for_clip(trailer, "America/New_York"),
                         {"title": "Home Alone", "showing": "Next Showing: Friday 3:15 PM",
                          "libraryId": "tt0000002", "posterUrl": "https://example.com/promoted.jpg"})
        promoted.pop("posterUrl")
        self.assertEqual(player.promotion_label_for_clip(trailer, "America/New_York")["posterUrl"], "")
        welcome = player.PromoClip(path=Path("welcome.mp4"), duration=60, kind="welcome")
        self.assertIsNone(player.promotion_label_for_clip(welcome, "America/New_York"))

    def test_promo_countdown_skips_completed_show_still_in_its_scheduled_window(self):
        completed = scheduled("tt0000001", "2026-01-01", "20:00:00")
        upcoming = scheduled("tt0000002", "2026-01-01", "22:30:00")
        schedule = {"timezone": "America/New_York", "shows": [completed, upcoming]}
        now = datetime(2026, 1, 1, 21, 0, tzinfo=TZ)
        state = {"key": player.show_key(completed), "status": "completed"}
        active = player.active_show(schedule, {}, now)
        self.assertEqual(active, completed)
        self.assertEqual(player.countdown_target(schedule, state, active, now), upcoming)

    def test_up_next_covers_between_show_gap_and_waiting_for_a_clip(self):
        first = scheduled("tt0000001", "2026-01-01", "09:00:00")
        upcoming = scheduled("tt0000002", "2026-01-01", "12:00:00",
                             title="Next Movie", posterUrl="https://example.com/poster.jpg")
        schedule = {"timezone": "America/New_York", "shows": [first, upcoming]}
        state = {"key": player.show_key(first), "status": "completed"}
        now = datetime(2026, 1, 1, 10, 0, tzinfo=TZ)
        details = player.up_next_state(schedule, state, now)
        self.assertEqual(details["title"], "Next Movie")
        self.assertEqual(details["showtime"], "12:00 PM")
        self.assertEqual(details["posterUrl"], "https://example.com/poster.jpg")
        self.assertEqual(details["startsAt"], datetime(2026, 1, 1, 12, 0, tzinfo=TZ).timestamp())
        now = datetime(2026, 1, 1, 12, 0, 5, tzinfo=TZ)
        self.assertEqual(player.up_next_state(schedule, state, now, upcoming, True)["title"], "Next Movie")
        self.assertIsNone(player.up_next_state(schedule, state, now, upcoming))

    def test_up_next_hidden_overnight_until_fifteen_minutes_before_first_show(self):
        first = scheduled("tt0000001", "2026-01-02", "09:00:00")
        schedule = {"timezone": "America/New_York", "shows": [first]}
        self.assertIsNone(player.up_next_state(schedule, {}, datetime(2026, 1, 1, 22, 0, tzinfo=TZ)))
        self.assertIsNone(player.up_next_state(schedule, {}, datetime(2026, 1, 2, 8, 44, tzinfo=TZ)))
        self.assertIsNotNone(player.up_next_state(schedule, {}, datetime(2026, 1, 2, 8, 45, tzinfo=TZ)))
        first["startTime"] = "00:05:00"
        self.assertIsNotNone(player.up_next_state(schedule, {}, datetime(2026, 1, 1, 23, 55, tzinfo=TZ)))
        previous = scheduled("tt0000002", "2026-01-01", "22:00:00")
        schedule["shows"].insert(0, previous)
        state = {"key": player.show_key(previous), "status": "completed"}
        self.assertIsNotNone(player.up_next_state(schedule, state, datetime(2026, 1, 1, 23, 55, tzinfo=TZ),
                                                  playing_clip=True))

    def test_post_show_context_is_limited_to_fifteen_minutes(self):
        completed = scheduled("tt0000001", "2026-01-01", "20:00:00")
        tomorrow = scheduled("tt0000002", "2026-01-02", "20:00:00")
        schedule = {"timezone": "America/New_York", "shows": [completed, tomorrow]}
        now = datetime(2026, 1, 1, 22, 10, tzinfo=TZ)
        state = {
            "key": player.show_key(completed), "status": "completed",
            "completedAt": now.timestamp() - 600,
        }
        target, countdown, budget, post_show = player.promotional_context(schedule, state, now)
        self.assertEqual(target, completed)
        self.assertIsNone(countdown)
        self.assertEqual(budget, 300)
        self.assertTrue(post_show)
        state["completedAt"] = now.timestamp() - 901
        target, countdown, budget, post_show = player.promotional_context(schedule, state, now)
        self.assertIsNone(target)
        self.assertEqual(budget, 0)
        self.assertFalse(post_show)

    def test_duration_cache_uses_file_metadata_and_invalidates_changed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "trailer.mp4"
            media.write_bytes(b"media")
            calls = root / "calls"
            executable = root / "duration"
            executable.write_text(
                f"#!{Path('/usr/bin/env').resolve()} python3\n"
                f"from pathlib import Path\n"
                f"calls = Path({str(calls)!r})\n"
                "calls.write_text(str(int(calls.read_text()) + 1) if calls.exists() else '1')\n"
                "print('120.5')\n",
                encoding="utf-8",
            )
            executable.chmod(0o755)
            cache = player.DurationCache(root / "cache.json", executable)
            self.assertEqual(cache.duration(media), 120.5)
            self.assertEqual(cache.duration(media), 120.5)
            self.assertEqual(calls.read_text(), "1")
            media.write_bytes(b"changed media")
            self.assertEqual(cache.duration(media), 120.5)
            self.assertEqual(calls.read_text(), "2")


if __name__ == "__main__":
    unittest.main()
