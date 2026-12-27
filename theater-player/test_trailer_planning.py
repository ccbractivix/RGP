import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import theater_player as player


TZ = ZoneInfo("America/New_York")


def scheduled(library_id, date, time="20:00:00", **changes):
    show = {
        "id": library_id, "date": date, "startTime": time, "endTime": "22:00:00",
        "runtimeMin": 120, "libraryId": library_id, "title": library_id,
        "blockedByClosure": False, "isHoliday": False, "kidFriendlyTrailersOnly": False,
    }
    show.update(changes)
    return show


class TrailerPlanningTests(unittest.TestCase):
    def test_multiple_trailer_folders_sync_and_incomplete_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            regular = root / "Trailers"
            christmas = root / "Trailers Christmas"
            regular.mkdir()
            christmas.mkdir()
            (regular / "[tt0000002] Trailer.mp4").write_bytes(b"regular")
            (christmas / "[tt0000003] Trailer.mp4").write_bytes(b"christmas")
            (christmas / "[tt0000002] Duplicate.mp4").write_bytes(b"regular")
            config = {"movie_folder": str(root), "trailers_folder": str(regular),
                      "additional_trailers_folders": [str(christmas)],
                      "promo_extensions": [".mp4"], "player_sync_token": "secret",
                      "trailer_inventory_url": "https://example.test", "schedule_timeout_seconds": 1}
            with patch.object(player, "urlopen") as urlopen:
                urlopen.return_value.__enter__.return_value.status = 200
                self.assertTrue(player.sync_inventory(config, lambda _: 10))
                payload = json.loads(urlopen.call_args.args[0].data)
                self.assertTrue(payload["complete"])
                self.assertEqual(len(payload["clips"]), 2)
                config["additional_trailers_folders"] = [str(root)]
                self.assertTrue(player.sync_inventory(config, lambda _: 10))
                self.assertEqual(len(json.loads(urlopen.call_args.args[0].data)["clips"]), 2)
                config["additional_trailers_folders"] = [str(root / "missing")]
                self.assertFalse(player.sync_inventory(config, lambda _: 10))
                payload = json.loads(urlopen.call_args.args[0].data)
                self.assertFalse(payload["complete"])
                self.assertEqual(len(payload["clips"]), 1)
                empty = root / "empty"
                empty.mkdir()
                config["additional_trailers_folders"] = [str(empty)]
                self.assertFalse(player.sync_inventory(config, lambda _: 10))
                self.assertFalse(json.loads(urlopen.call_args.args[0].data)["complete"])

    def test_christmas_trailer_selection_and_movie_search_exclusion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            regular = root / "Trailers"
            christmas = root / "Trailers Christmas"
            regular.mkdir()
            christmas.mkdir()
            movie = root / "[tt0000002] Movie.mp4"
            movie.write_bytes(b"feature")
            trailer = christmas / "[tt0000002] Trailer.mp4"
            trailer.write_bytes(b"christmas")
            config = {"movie_folder": str(root), "trailers_folder": str(regular),
                      "additional_trailers_folders": [str(christmas)],
                      "recursive_search": True, "media_extensions": [".mp4"]}
            self.assertEqual(player.find_movie_file(root, "tt0000002", config), movie)
            target = scheduled("tt0000001", "2026-01-01", "20:00:00",
                               kidFriendlyTrailersOnly=True)
            promoted = scheduled("tt0000002", "2026-01-02", "20:00:00")
            approval = {"clipId": player.clip_identity(trailer), "state": "available",
                        "disabled": False, "childApproved": True}
            schedule = {"shows": [target, promoted], "trailerSettings": {"clips": [approval]}}
            args = (schedule, target, datetime(2026, 1, 1, 19, 0, tzinfo=TZ),
                    player.trailer_folders(config), root / "Welcome", [".mp4"], 120, lambda _: 60)
            self.assertEqual([clip.path for clip in player.build_lineup(*args)], [trailer])
            approval["childApproved"] = False
            self.assertEqual(player.build_lineup(*args), [])

    def test_invalid_additional_trailer_folders_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for value in ("Trailers Christmas", [""], [12]):
                path.write_text(json.dumps({"movie_folder": directory, "additional_trailers_folders": value}))
                with self.assertRaisesRegex(ValueError, "additional_trailers_folders"):
                    player.load_config(path)

    def test_inventory_missing_or_recursive_scan_failure_is_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(player.inventory_payload(root / "missing", [".mp4"], lambda _: 10), ([], False))
            self.assertEqual(player.inventory_payload(root, [".mp4"], lambda _: 10), ([], False))
            def failing_walk(_path, onerror):
                yield str(root), [], []
                onerror(PermissionError("cannot scan subdirectory"))
            with patch.object(player.os, "walk", side_effect=failing_walk):
                self.assertEqual(player.inventory_payload(root, [".mp4"], lambda _: 10), ([], False))
            config = {"trailers_folder": str(root / "missing"), "promo_extensions": [".mp4"],
                      "player_sync_token": "secret", "trailer_inventory_url": "https://example.test",
                      "schedule_timeout_seconds": 1}
            with patch.object(player, "urlopen") as urlopen:
                urlopen.return_value.__enter__.return_value.status = 200
                player.sync_inventory(config, lambda _: 10)
                self.assertFalse(json.loads(urlopen.call_args.args[0].data)["complete"])

    def test_settings_missing_expired_and_partial_fail_closed_on_refresh(self):
        show = scheduled("tt0000001", "2026-01-01")
        schedule = {"shows": [show]}
        valid = {"cachedAt": 100, "clips": [], "mainFeatures": [],
                 "titles": [{"id": show["libraryId"], "kidFriendlyTrailersOnly": False}]}
        player.apply_trailer_settings(schedule, valid, 105, 10)
        self.assertIs(show["kidFriendlyTrailersOnly"], False)
        player.apply_trailer_settings(schedule, valid, 111, 10)
        self.assertIsNone(show["kidFriendlyTrailersOnly"])
        self.assertEqual(schedule["trailerSettings"], {})
        player.apply_trailer_settings(schedule, {**valid, "titles": []}, 105, 10)
        self.assertIsNone(show["kidFriendlyTrailersOnly"])
        player.apply_trailer_settings(schedule, {}, 105, 10)
        self.assertIsNone(show["kidFriendlyTrailersOnly"])

    def test_expired_cached_settings_are_rejected_after_failed_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            player.write_state(path, {"cachedAt": 100, "clips": [], "titles": [], "mainFeatures": []})
            config = {"trailer_settings_cache_file": str(path), "trailer_settings_url": "url",
                      "player_sync_token": "token", "schedule_timeout_seconds": 1,
                      "schedule_max_age_seconds": 10}
            with patch.object(player, "fetch_player_json", side_effect=OSError("offline")), \
                 patch.object(player.time, "time", return_value=105):
                self.assertEqual(player.fetch_trailer_settings(config)["cachedAt"], 100)
            with patch.object(player, "fetch_player_json", side_effect=OSError("offline")), \
                 patch.object(player.time, "time", return_value=111):
                self.assertEqual(player.fetch_trailer_settings(config), {})

    def test_main_feature_uses_target_day_even_if_marked_showing_is_past(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); trailers = root / "Trailers"; trailers.mkdir()
            welcome = root / "Welcome"; welcome.mkdir()
            feature = trailers / "[tt0000002] Feature.mp4"; feature.write_bytes(b"feature")
            other = trailers / "[tt0000003] Other.mp4"; other.write_bytes(b"other")
            marked = scheduled("tt0000002", "2026-01-01", "10:00:00")
            target = scheduled("tt0000001", "2026-01-01", "20:00:00")
            again = scheduled("tt0000002", "2026-01-02", "20:00:00")
            tomorrow_main = scheduled("tt0000003", "2026-01-02", "18:00:00")
            settings = {"clips": [{"clipId": player.clip_identity(path), "state": "available",
                                   "childApproved": True, "disabled": False} for path in (feature, other)],
                        "mainFeatures": [
                            {"date": marked["date"], "startTime": marked["startTime"], "libraryId": marked["libraryId"]},
                            {"date": tomorrow_main["date"], "startTime": tomorrow_main["startTime"], "libraryId": tomorrow_main["libraryId"]}]}
            schedule = {"shows": [marked, target, again, tomorrow_main], "trailerSettings": settings}
            lineup = player.build_lineup(schedule, target, datetime(2026, 1, 1, 19, 0, tzinfo=TZ),
                                        trailers, welcome, [".mp4"], 60 + 60,
                                        lambda path: 60)
            self.assertEqual([clip.path for clip in lineup], [other, feature])
            settings["mainFeatures"] = settings["mainFeatures"][1:]
            lineup = player.build_lineup(schedule, target, datetime(2026, 1, 1, 19, 0, tzinfo=TZ),
                                        trailers, welcome, [".mp4"], 90,
                                        lambda path: 90 if path == feature else 60)
            self.assertEqual([clip.path for clip in lineup], [feature])

    def test_promotes_repeat_showings_for_seven_days_with_same_holiday_rules(self):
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
                scheduled("tt0000008", "2026-01-08", "20:30:00"),
            ],
        }
        now = datetime(2026, 1, 1, 18, 0, tzinfo=TZ)
        ids = {show["libraryId"] for show in player.promotion_targets(schedule, target, now)}
        self.assertEqual(ids, {"tt0000002", "tt0000003", "tt0000004", "tt0000005", "tt0000006", "tt0000007"})

    def test_unknown_weekly_end_blocks_promotion_until_known(self):
        unknown = scheduled("tt0000002", "2026-01-04", "17:00:00", runtimeMin=None, endTime="")
        target = scheduled("tt0000001", "2026-01-05", "10:00:00")
        upcoming = scheduled("tt0000002", "2026-01-06", "20:30:00")
        now = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
        self.assertEqual(player.promotion_targets(
            {"timezone": "America/New_York", "shows": [target, unknown, upcoming]}, target, now
        ), [upcoming])

    def test_weekly_cooldown_releases_at_monday_even_before_twenty_four_hours(self):
        last = scheduled("tt0000002", "2026-01-04", "22:30:00", runtimeMin=60, endTime="23:30:00")
        target = scheduled("tt0000001", "2026-01-04", "23:50:00")
        future = scheduled("tt0000002", "2026-01-05", "00:15:00")
        schedule = {"timezone": "America/New_York", "shows": [last, target, future]}
        before_monday = datetime(2026, 1, 4, 23, 45, tzinfo=TZ)
        self.assertEqual(player.promotion_targets(schedule, target, before_monday), [])
        at_monday = datetime(2026, 1, 5, 0, 0, tzinfo=TZ)
        self.assertEqual(
            [show["date"] for show in player.promotion_targets(schedule, target, at_monday)],
            ["2026-01-05"],
        )

    def test_observed_movie_end_overrides_scheduled_runtime_for_cooldown(self):
        last = scheduled("tt0000002", "2026-01-05", "17:00:00", runtimeMin=180, endTime="20:00:00")
        target = scheduled("tt0000001", "2026-01-06", "19:30:00")
        future = scheduled("tt0000002", "2026-01-12", "20:30:00")
        schedule = {"timezone": "America/New_York", "shows": [last, target, future]}
        now = datetime(2026, 1, 6, 19, 0, tzinfo=TZ)
        self.assertEqual(player.promotion_targets(schedule, target, now), [])
        schedule["actualEndTimes"] = {
            player.show_key(last): datetime(2026, 1, 5, 18, 30, tzinfo=TZ).timestamp(),
        }
        self.assertEqual(
            player.promotion_targets(schedule, target, now),
            [future],
        )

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
            welcome_70.write_bytes(b"welcome seventy")
            welcome_50.write_bytes(b"welcome fifty")
            target = scheduled("tt0000001", "2026-01-01", "20:00:00")
            promoted = scheduled("tt0000002", "2026-01-02", "20:30:00")
            schedule = {"timezone": "America/New_York", "shows": [target, promoted]}
            durations = {trailer: 60, welcome_70: 70, welcome_50: 50}
            schedule["trailerSettings"] = {"clips": [{
                "clipId": player.clip_identity(trailer), "state": "available",
                "childApproved": False, "disabled": False,
            }]}
            lineup = player.build_lineup(
                schedule, target, datetime(2026, 1, 1, 19, 30, tzinfo=TZ),
                trailers, welcome, [".mp4"], 180, durations.__getitem__,
            )
            self.assertEqual(lineup[0].path, trailer)
            self.assertEqual({clip.path for clip in lineup[1:]}, {welcome_50, welcome_70})
            self.assertEqual(sum(clip.duration for clip in lineup), 180)
            self.assertEqual(lineup[0].kind, "trailer")
            self.assertEqual(lineup[0].next_show, promoted)
            repeated = player.build_lineup(
                schedule, target, datetime(2026, 1, 1, 19, 30, tzinfo=TZ),
                trailers, welcome, [".mp4"], 180, durations.__getitem__,
                {str(trailer.resolve())},
            )
            self.assertNotIn(trailer, [clip.path for clip in repeated])

    def test_kid_friendly_target_only_gets_explicitly_approved_trailers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trailers = root / "Trailers"
            welcome = root / "Welcome"
            trailers.mkdir(); welcome.mkdir()
            trailer = trailers / "[tt0000002] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            target = scheduled("tt0000001", "2026-01-01", "20:00:00", kidFriendlyTrailersOnly=True)
            promoted = scheduled("tt0000002", "2026-01-02", "20:30:00")
            schedule = {"timezone": "America/New_York", "shows": [target, promoted],
                        "trailerSettings": {"clips": [{
                            "clipId": player.clip_identity(trailer), "state": "available",
                            "childApproved": False, "disabled": False,
                        }]}}
            lineup = player.build_lineup(
                schedule, target, datetime(2026, 1, 1, 19, 30, tzinfo=TZ),
                trailers, welcome, [".mp4"], 180, lambda _path: 60,
            )
            self.assertNotIn(trailer, [clip.path for clip in lineup])
            target["kidFriendlyTrailersOnly"] = None
            lineup = player.build_lineup(
                schedule, target, datetime(2026, 1, 1, 19, 30, tzinfo=TZ),
                trailers, welcome, [".mp4"], 180, lambda _path: 60,
            )
            self.assertNotIn(trailer, [clip.path for clip in lineup])

    def test_trailer_cutoff_is_strictly_more_than_sixty_one_seconds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trailers = root / "Trailers"
            welcome = root / "Welcome"
            trailers.mkdir(); welcome.mkdir()
            trailer = trailers / "[tt0000002] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            target = scheduled("tt0000001", "2026-01-01", "20:00:00")
            promoted = scheduled("tt0000002", "2026-01-02", "20:30:00")
            schedule = {"timezone": "America/New_York", "shows": [target, promoted],
                        "trailerSettings": {"clips": [{
                            "clipId": player.clip_identity(trailer), "state": "available",
                            "childApproved": True, "disabled": False,
                        }]}}
            args = (schedule, target, datetime(2026, 1, 1, 19, 0, tzinfo=TZ),
                    trailers, welcome, [".mp4"])
            self.assertEqual(player.build_lineup(*args, 61, lambda _path: 30), [])
            self.assertEqual(player.build_lineup(*args, 62, lambda _path: 30)[0].path, trailer)

    def test_clip_identity_survives_rename_but_not_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.mp4"
            renamed = Path(directory) / "renamed.mp4"
            first.write_bytes(b"same trailer")
            renamed.write_bytes(b"same trailer")
            identity = player.clip_identity(first)
            self.assertEqual(identity, player.clip_identity(renamed))
            renamed.write_bytes(b"replacement clip")
            self.assertNotEqual(identity, player.clip_identity(renamed))

    def test_countdown_and_promo_label_format(self):
        now = datetime(2026, 1, 1, 19, 45, tzinfo=TZ)
        start = datetime(2026, 1, 1, 20, 0, tzinfo=TZ)
        self.assertEqual(player.countdown_label(start, now), "Next movie starts in 15:00")
        self.assertEqual(player.countdown_label(start, start + timedelta(seconds=1)), "Starting soon")
        self.assertEqual(
            player.format_next_show(scheduled("tt0000002", "2026-01-02", "15:15:00"), "America/New_York"),
            "Next Showing: Friday 3:15 PM",
        )

    def test_trailer_overlay_uses_promoted_movie_poster(self):
        show = scheduled("tt0000002:v3", "2026-01-02", "15:15:00",
                         posterUrl="https://example.com/promoted.jpg")
        clip = player.PromoClip(path=Path("trailer.mp4"), duration=60, kind="trailer",
                                title="Promoted movie", next_show=show)
        self.assertEqual(player.promotion_label_for_clip(clip, "America/New_York"), {
            "title": "Promoted movie", "showing": "Next Showing: Friday 3:15 PM",
            "libraryId": "tt0000002", "posterUrl": "https://example.com/promoted.jpg",
        })
        show.pop("posterUrl")
        self.assertEqual(player.promotion_label_for_clip(clip, "America/New_York")["posterUrl"], "")
        welcome = player.PromoClip(path=Path("welcome.mp4"), duration=60, kind="welcome")
        self.assertIsNone(player.promotion_label_for_clip(welcome, "America/New_York"))

    def test_up_next_over_clip_and_overnight(self):
        first = scheduled("tt0000001", "2026-01-01", "09:00:00")
        upcoming = scheduled("tt0000002:v3", "2026-01-01", "12:00:00",
                             title="Next Movie", posterUrl="https://example.com/poster.jpg")
        schedule = {"timezone": "America/New_York", "shows": [first, upcoming]}
        state = {"key": player.show_key(first), "status": "completed"}
        gap = datetime(2026, 1, 1, 10, 0, tzinfo=TZ)
        details = player.up_next_state(schedule, state, gap)
        self.assertEqual(details["title"], "Next Movie")
        self.assertEqual(details["libraryId"], "tt0000002")
        self.assertEqual(details["posterUrl"], "https://example.com/poster.jpg")
        self.assertEqual(details["estimatedEnd"], "2:00 PM")
        planned_start = datetime(2026, 1, 1, 12, 3, tzinfo=TZ)
        details = player.up_next_state(
            schedule, state, gap, upcoming, True, expected_clip_end=planned_start.timestamp()
        )
        self.assertEqual(details["estimatedEnd"], "2:03 PM")
        at_start = datetime(2026, 1, 1, 12, 0, 5, tzinfo=TZ)
        self.assertEqual(player.up_next_state(schedule, state, at_start, upcoming, True)["title"], "Next Movie")
        delayed = datetime(2026, 1, 1, 12, 10, tzinfo=TZ)
        self.assertEqual(player.up_next_state(schedule, state, delayed, upcoming, True)["estimatedEnd"],
                         "2:10 PM")
        self.assertIsNone(player.up_next_state(schedule, state, at_start, upcoming))
        tomorrow = scheduled("tt0000003", "2026-01-02", "09:00:00")
        schedule["shows"] = [tomorrow]
        self.assertIsNone(player.up_next_state(schedule, {}, datetime(2026, 1, 2, 8, 44, tzinfo=TZ)))
        self.assertIsNotNone(player.up_next_state(schedule, {}, datetime(2026, 1, 2, 8, 45, tzinfo=TZ)))

    def test_up_next_estimated_end_handles_midnight_and_unknown_runtime(self):
        show = scheduled("tt0000001", "2026-01-01", "23:30:00", runtimeMin=90)
        schedule = {"timezone": "America/New_York", "shows": [show]}
        before = datetime(2026, 1, 1, 23, 20, tzinfo=TZ)
        self.assertEqual(player.up_next_state(schedule, {}, before)["estimatedEnd"], "1:00 AM (+1d)")
        show["runtimeMin"] = None
        self.assertIsNone(player.up_next_state(schedule, {}, before)["estimatedEnd"])

    def test_unknown_runtime_has_no_guessed_end_and_still_starts_and_counts_down(self):
        unknown = scheduled(
            "tt0000001", "2026-01-01", "20:00:00",
            runtimeMin=None, endTime="22:00:00",
        )
        window = player.show_window(unknown, "America/New_York")
        self.assertIsNotNone(window)
        self.assertEqual(window[0].hour, 20)
        self.assertIsNone(window[1])
        schedule = {"timezone": "America/New_York", "shows": [unknown]}
        before = datetime(2026, 1, 1, 19, 59, tzinfo=TZ)
        at_start = datetime(2026, 1, 1, 20, 0, tzinfo=TZ)
        self.assertEqual(player.next_scheduled_show(schedule, before), unknown)
        self.assertIs(player.active_show(schedule, {}, at_start), unknown)

    def test_unknown_runtime_completed_state_prevents_replay_once(self):
        unknown = scheduled("tt0000001", "2026-01-01", "20:00:00", runtimeMin=None)
        schedule = {"timezone": "America/New_York", "shows": [unknown]}
        now = datetime(2026, 1, 1, 20, 10, tzinfo=TZ)
        state = {"key": player.show_key(unknown), "status": "completed"}
        self.assertEqual(player.countdown_target(schedule, state, player.active_show(schedule, {}, now), now),
                         player.next_scheduled_show(schedule, now))

    def test_unknown_runtime_late_start_window_is_bounded_and_closed_show_is_ignored(self):
        unknown = scheduled("tt0000001", "2026-01-01", "20:00:00", runtimeMin=None)
        schedule = {"timezone": "America/New_York", "shows": [unknown]}
        before_deadline = datetime(2026, 1, 1, 20, 14, 59, tzinfo=TZ)
        at_deadline = datetime(2026, 1, 1, 20, 15, tzinfo=TZ)
        self.assertIs(player.active_show(schedule, {}, before_deadline), unknown)
        self.assertIsNone(player.active_show(schedule, {}, at_deadline))
        unknown["blockedByClosure"] = True
        self.assertIsNone(player.active_show(schedule, {}, before_deadline))

    def test_staged_media_is_immutable_and_replaced_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mp4"
            source.write_bytes(b"approved content")
            identity = player.clip_identity(source)
            staged = player.stage_controlled_media(source, identity, root / "controlled")
            staged_before = staged.read_bytes()
            source.write_bytes(b"replacement content")
            with self.assertRaises(ValueError):
                player.stage_controlled_media(source, identity, root / "controlled")
            self.assertEqual(staged.read_bytes(), staged_before)

    def test_staged_cleanup_preserves_protected_snapshot_and_does_not_nest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mp4"
            source.write_bytes(b"approved")
            identity = player.clip_identity(source)
            folder = root / "controlled"
            staged = player.stage_controlled_media(source, identity, folder)
            self.assertEqual(player.stage_controlled_media(staged, identity, folder), staged)
            other = folder / ("a" * 32 + "-old.mp4")
            other.write_bytes(b"old")
            unrelated = folder / "unrelated.txt"
            unrelated.write_bytes(b"keep")
            player.cleanup_controlled_media(folder, retain=0, protected_paths=[staged])
            self.assertTrue(staged.exists())
            self.assertFalse(other.exists())
            self.assertTrue(unrelated.exists())
            player.cleanup_controlled_media(folder, retain=0)
            self.assertFalse(staged.exists())

    def test_duration_cache_concurrent_writers_preserve_distinct_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "cache.json"
            caches = [player.DurationCache(path, root / "duration") for _ in range(2)]
            barrier = threading.Barrier(2)
            errors = []
            def save(index):
                try:
                    cache = caches[index]
                    key = f"clip-{index}"
                    cache.entries[key] = {"fingerprint": [index], "duration": 30}
                    barrier.wait(timeout=3)
                    cache._save(key)
                except Exception as exc:
                    errors.append(exc)
            threads = [threading.Thread(target=save, args=(i,)) for i in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertFalse(errors)
            self.assertEqual(set(json.loads(path.read_text())), {"clip-0", "clip-1"})
            self.assertFalse(list(root.glob("*.tmp")))

    def test_promo_countdown_skips_completed_show_still_in_its_scheduled_window(self):
        completed = scheduled("tt0000001", "2026-01-01", "20:00:00")
        upcoming = scheduled("tt0000002", "2026-01-01", "22:30:00")
        schedule = {"timezone": "America/New_York", "shows": [completed, upcoming]}
        now = datetime(2026, 1, 1, 21, 0, tzinfo=TZ)
        state = {"key": player.show_key(completed), "status": "completed"}
        active = player.active_show(schedule, {}, now)
        self.assertEqual(active, completed)
        self.assertEqual(player.countdown_target(schedule, state, active, now), upcoming)

    def test_final_movie_has_no_post_show_promotional_context(self):
        completed = scheduled("tt0000001", "2026-01-01", "20:00:00")
        tomorrow = scheduled("tt0000002", "2026-01-02", "20:00:00")
        schedule = {"timezone": "America/New_York", "shows": [completed, tomorrow]}
        now = datetime(2026, 1, 1, 22, 10, tzinfo=TZ)
        state = {
            "key": player.show_key(completed), "status": "completed",
            "completedAt": now.timestamp() - 600,
        }
        target, countdown, budget, post_show = player.promotional_context(schedule, state, now)
        self.assertIsNone(target)
        self.assertEqual(countdown, datetime(2026, 1, 2, 20, 0, tzinfo=TZ))
        self.assertEqual(budget, 0)
        self.assertFalse(post_show)
        state["completedAt"] = now.timestamp() - 901
        target, countdown, budget, post_show = player.promotional_context(schedule, state, now)
        self.assertIsNone(target)
        self.assertEqual(budget, 0)
        self.assertFalse(post_show)

    def test_promos_can_start_after_previous_show_finishes_early(self):
        previous = scheduled("tt0000001", "2026-01-01", "20:00:00")
        upcoming = scheduled("tt0000002", "2026-01-01", "22:30:00")
        schedule = {"timezone": "America/New_York", "shows": [previous, upcoming]}
        now = datetime(2026, 1, 1, 21, 0, tzinfo=TZ)
        state = {"key": player.show_key(previous), "status": "completed",
                 "completedAt": now.timestamp() - 10}
        target, _, budget, _ = player.promotional_context(schedule, state, now)
        self.assertEqual(target, upcoming)
        self.assertEqual(budget, 90 * 60)
        for invalid in (
            {**state, "key": player.show_key(upcoming)},
            {**state, "status": "failed"},
            {**state, "completedAt": now.timestamp() + 10},
        ):
            self.assertIsNone(player.promotional_context(schedule, invalid, now)[0])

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
