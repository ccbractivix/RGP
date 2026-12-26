import contextlib
import http.server
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import theater_player as player


TZ = ZoneInfo("America/New_York")
RealPlaybackWorker = player.PlaybackWorker


class InlineWorker:
    def __init__(self, config):
        self.config = config
        self.request = None
        self.plan = None

    @property
    def snapshot(self):
        try:
            schedule = player.fetch_json(self.config["schedule_url"], 1)
            return player.WorkerSnapshot(json.dumps(schedule, sort_keys=True).encode(),
                                         player.time.monotonic(), b"{}", True)
        except (OSError, ValueError):
            return player.WorkerSnapshot()

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if name != "request" or value is None:
            return
        schedule = json.loads(value.schedule_json)
        target = next(s for s in schedule["shows"] if player.show_key(s) == value.target_key)
        cache = player.DurationCache(Path(self.config["trailer_duration_cache_file"]),
                                     Path(self.config["media_duration_executable"]))
        clips = player.build_lineup(
            schedule, target, player.timestamp_in_timezone(value.now, schedule.get("timezone", "America/New_York")),
            player.trailer_folders(self.config), Path(self.config["welcome_clips_folder"]),
            self.config["promo_extensions"], value.available_seconds, cache.duration, set(value.played),
        )
        clips = tuple(
            player.PromoClip(
                clip.path, clip.duration, clip.kind, clip.title, clip.next_show,
                clip.identity or player.clip_identity(clip.path),
                clip.fingerprint or player.clip_fingerprint(clip.path),
                player.load_verified_clip(clip.path, clip.identity or player.clip_identity(clip.path)))
            for clip in clips
        )
        self.plan = player.PlanResult(value.key, clips)

    def stop(self):
        pass


def movie(**changes):
    show = {
        "id": 1, "date": "2026-12-15", "startTime": "23:30:00",
        "endTime": "01:30:00", "runtimeMin": 120,
        "libraryId": "tt1234567", "title": "Movie", "blockedByClosure": False,
        "kidFriendlyTrailersOnly": False,
    }
    show.update(changes)
    return show


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.worker_patch = patch.object(player, "PlaybackWorker", InlineWorker)
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)

    def test_blocked_inventory_scanner_does_not_delay_scheduled_movie(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            show = movie(date="2026-12-15", startTime="20:05:00")
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable, "schedule_url": "test",
                "trailer_settings_url": "test", "trailer_inventory_url": "test",
                "player_sync_token": "secret", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            config = player.load_config(config_path)
            started, release = threading.Event(), threading.Event()
            def blocked_scan(*_args):
                started.set()
                release.wait(5)
            with (
                patch.object(player, "fetch_json", return_value={"timezone": "America/New_York", "shows": [show]}),
                patch.object(player, "fetch_trailer_settings", return_value={}),
                patch.object(player, "sync_inventory", side_effect=blocked_scan),
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                worker = RealPlaybackWorker(config)
                try:
                    self.assertTrue(started.wait(2))
                    deadline = time.monotonic() + 2
                    while not worker.snapshot.schedule_json and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(worker.snapshot.schedule_json)
                    def launch(controller, _source, _offset):
                        controller.process = unittest.mock.Mock(pid=1234)
                    play_movie.side_effect = launch
                    now = datetime(2026, 12, 15, 20, 6, tzinfo=TZ).timestamp()
                    with patch.object(player.time, "time", return_value=now), \
                         patch.object(player.time, "sleep", side_effect=SystemExit):
                        with self.assertRaises(SystemExit):
                            player.run_locked(config, root / "player-state.json", worker)
                    play_movie.assert_called_once()
                    worker.stop()
                    self.assertTrue(worker.thread.is_alive())
                finally:
                    worker.stop()
                    release.set()
                    worker.thread.join(2)
                    worker.schedule_thread.join(2)
                    self.assertFalse(worker.thread.is_alive())
                    self.assertFalse(worker.schedule_thread.is_alive())

    def test_schedule_refresh_continues_while_scan_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            config = player.load_config(config_path)
            started, release = threading.Event(), threading.Event()
            count = 0
            def fetch(*_args):
                nonlocal count
                count += 1
                return {"shows": [movie(title=f"revision {count}")]}
            def scan(*_args):
                started.set()
                release.wait(10)
                return False
            with patch.object(player, "fetch_json", side_effect=fetch), \
                 patch.object(player, "sync_inventory", side_effect=scan):
                worker = RealPlaybackWorker(config)
                try:
                    self.assertTrue(started.wait(2))
                    deadline = time.monotonic() + 4
                    while time.monotonic() < deadline:
                        snapshot = worker.snapshot
                        if snapshot.schedule_json and int(json.loads(snapshot.schedule_json)["shows"][0]["title"].split()[-1]) >= 2:
                            break
                        time.sleep(0.02)
                    else:
                        self.fail("Schedule was not refreshed while scan was blocked")
                    self.assertFalse(snapshot.scan_complete)
                    self.assertTrue(worker.thread.is_alive())
                finally:
                    worker.stop()
                    release.set()
                    worker.thread.join(2)
                    worker.schedule_thread.join(2)
                    self.assertFalse(worker.thread.is_alive())
                    self.assertFalse(worker.schedule_thread.is_alive())

    def test_incomplete_worker_scan_does_not_enable_promos(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            config = player.load_config(config_path)
            scanned = threading.Event()
            def incomplete(*_args):
                scanned.set()
                return False
            with (
                patch.object(player, "fetch_json", return_value={"timezone": "America/New_York", "shows": []}),
                patch.object(player, "sync_inventory", side_effect=incomplete),
            ):
                worker = RealPlaybackWorker(config)
                try:
                    self.assertTrue(scanned.wait(2))
                    self.assertFalse(worker.snapshot.scan_complete)
                    self.assertIsNone(worker.plan)
                finally:
                    worker.stop()
                    worker.thread.join(2)
                    worker.schedule_thread.join(2)
                    self.assertFalse(worker.thread.is_alive())
                    self.assertFalse(worker.schedule_thread.is_alive())

    def test_blocked_preparation_does_not_delay_movie_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            welcome = root / "Welcome Clips"
            welcome.mkdir()
            (welcome / "welcome.mp4").write_bytes(b"welcome")
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            config = player.load_config(config_path)
            show = movie(date="2026-12-15", startTime="20:05:00")
            schedule = {"timezone": "America/New_York", "shows": [show]}
            started, release = threading.Event(), threading.Event()
            def blocked_stage(*_args):
                started.set()
                release.wait(5)
                raise OSError("preparation unavailable")
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "sync_inventory", return_value=False),
                patch.object(player.DurationCache, "duration", return_value=30),
                patch.object(player, "load_verified_clip", side_effect=blocked_stage),
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                worker = RealPlaybackWorker(config)
                try:
                    worker.allow_preparation = True
                    worker.request = player.PlanRequest(
                        ("gap",), json.dumps(schedule).encode(), player.show_key(show),
                        datetime(2026, 12, 15, 20, 3, tzinfo=TZ).timestamp(), 120, frozenset())
                    self.assertTrue(started.wait(3))
                    deadline = time.monotonic() + 2
                    while not worker.snapshot.schedule_json and time.monotonic() < deadline:
                        time.sleep(0.01)
                    play_movie.side_effect = lambda controller, *_args: setattr(
                        controller, "process", unittest.mock.Mock(pid=1234))
                    with patch.object(player.time, "time", return_value=datetime(
                        2026, 12, 15, 20, 5, tzinfo=TZ).timestamp()), \
                         patch.object(player.time, "sleep", side_effect=SystemExit):
                        with self.assertRaises(SystemExit):
                            player.run_locked(config, root / "player-state.json", worker)
                    play_movie.assert_called_once()
                    self.assertFalse(release.is_set())
                finally:
                    worker.stop()
                    release.set()
                    worker.thread.join(2)
                    worker.scan_thread.join(2)
                    worker.schedule_thread.join(2)

    def test_unverified_clips_do_not_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1,
            }))
            show = movie(date="2026-12-15", startTime="20:05:00")
            for kind in ("trailer", "welcome"):
                clip = root / f"{kind}.mp4"
                clip.write_bytes(b"untrusted bytes")
                with (
                    self.subTest(kind=kind),
                    patch.object(player, "fetch_json", return_value={"shows": [show]}),
                    patch.object(player, "apply_trailer_settings"),
                    patch.object(player, "build_lineup", return_value=[player.PromoClip(clip, 90, kind)]),
                    patch.object(player, "load_verified_clip", return_value=None),
                    patch.object(player.time, "time", return_value=datetime(2026, 12, 15, 20, 3, 30, tzinfo=TZ).timestamp()),
                    patch.object(player.time, "sleep", side_effect=SystemExit),
                    patch.object(player.signal, "signal"),
                    patch.object(player.PlaybackOverlay, "update"),
                    patch.object(player.VlcController, "play_clip") as play_clip,
                ):
                    with self.assertRaises(SystemExit):
                        player.run(config)
                    play_clip.assert_not_called()

    def test_existing_orphan_promo_prevents_staged_snapshot_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "controlled-media"
            stage.mkdir()
            old_clip = stage / ("a" * 32 + "-clip.mp4")
            old_clip.write_bytes(b"playing")
            progress = player.PromoProgress(root / "promo-progress.json")
            progress.set_promo("pending", 98765)
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1,
            }))
            config = player.load_config(config_path)
            schedule = {"shows": []}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "sync_inventory", return_value=False),
                patch.object(player, "process_exists", return_value=True),
                patch.object(player.signal, "signal"),
                patch.object(player.time, "sleep", side_effect=SystemExit),
            ):
                worker = RealPlaybackWorker(config)
                try:
                    with self.assertRaises(SystemExit):
                        player.run_locked(config, root / "player-state.json", worker)
                    self.assertFalse(worker.allow_preparation)
                    self.assertTrue(old_clip.exists())
                finally:
                    worker.stop()
                    worker.thread.join(2)
                    worker.scan_thread.join(2)
                    worker.schedule_thread.join(2)

    def test_blocked_scan_does_not_block_welcome_clip_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            welcome = root / "Welcome Clips"
            welcome.mkdir()
            (welcome / "welcome.mp4").write_bytes(b"welcome")
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            config = player.load_config(config_path)
            show = movie(date="2026-12-15", startTime="20:05:00")
            schedule = {"timezone": "America/New_York", "shows": [show]}
            started, release = threading.Event(), threading.Event()
            def blocked_scan(*_args):
                started.set()
                release.wait(10)
                return False
            with (
                patch.object(player, "sync_inventory", side_effect=blocked_scan),
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.DurationCache, "duration", return_value=30),
            ):
                worker = RealPlaybackWorker(config)
                try:
                    self.assertTrue(started.wait(2))
                    worker.allow_preparation = True
                    worker.request = player.PlanRequest(
                        ("gap",), json.dumps(schedule).encode(), player.show_key(show),
                        datetime(2026, 12, 15, 20, 3, tzinfo=TZ).timestamp(), 120, frozenset())
                    deadline = time.monotonic() + 3
                    while worker.plan is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertFalse(worker.snapshot.scan_complete)
                    self.assertIsNotNone(worker.plan)
                    self.assertEqual([clip.kind for clip in worker.plan.clips], ["welcome"])
                finally:
                    worker.stop()
                    release.set()
                    worker.scan_thread.join(2)
                    worker.thread.join(2)
                    worker.schedule_thread.join(2)

    def test_incomplete_inventory_still_plans_welcome_clips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            welcome = root / "Welcome Clips"
            welcome.mkdir()
            (welcome / "welcome.mp4").write_bytes(b"welcome")
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            config = player.load_config(config_path)
            show = movie(date="2026-12-15", startTime="20:05:00")
            schedule = {"timezone": "America/New_York", "shows": [show]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "sync_inventory", return_value=False),
                patch.object(player.DurationCache, "duration", return_value=30),
            ):
                worker = RealPlaybackWorker(config)
                try:
                    worker.allow_preparation = True
                    worker.request = player.PlanRequest(
                        ("gap",), json.dumps(schedule).encode(), player.show_key(show),
                        datetime(2026, 12, 15, 20, 3, tzinfo=TZ).timestamp(), 120, frozenset())
                    deadline = time.monotonic() + 3
                    while worker.plan is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertFalse(worker.snapshot.scan_complete)
                    self.assertIsNotNone(worker.plan)
                    self.assertEqual([clip.kind for clip in worker.plan.clips], ["welcome"])
                    staged = worker.plan.clips[0]
                    self.assertEqual(staged.path, welcome / "welcome.mp4")
                    self.assertEqual(staged.verified_data, (welcome / "welcome.mp4").read_bytes())
                finally:
                    worker.stop()
                    worker.thread.join(2)
                    worker.schedule_thread.join(2)
                    self.assertFalse(worker.thread.is_alive())
                    self.assertFalse(worker.schedule_thread.is_alive())

    def test_completed_promo_starts_movie_without_poll_interval_delay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clip = root / "welcome.mp4"
            clip.write_bytes(b"welcome")
            (root / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 10, "schedule_timeout_seconds": 1,
            }))
            show = movie(date="2026-12-15", startTime="20:05:00")
            before = datetime(2026, 12, 15, 20, 3, 30, tzinfo=TZ).timestamp()
            after = datetime(2026, 12, 15, 20, 5, 1, tzinfo=TZ).timestamp()
            process = unittest.mock.Mock(pid=1234, returncode=0)
            process.poll.side_effect = [None, 0]
            with (
                patch.object(player, "fetch_json", return_value={"timezone": "America/New_York", "shows": [show]}),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player, "build_lineup", return_value=[player.PromoClip(clip, 90, "welcome")]),
                patch.object(player.time, "time", return_value=before) as clock,
                patch.object(player.time, "sleep") as sleep,
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
                patch.object(player.VlcController, "play", autospec=True, side_effect=SystemExit) as play_movie,
            ):
                def wait(**_kwargs):
                    if process.wait.call_count == 1:
                        raise subprocess.TimeoutExpired("vlc", 0.25)
                    clock.return_value = after
                process.wait.side_effect = wait
                play_clip.side_effect = lambda controller, _path, _record: setattr(controller, "process", process)
                with self.assertRaises(SystemExit):
                    player.run(config)
                self.assertEqual(process.wait.call_args_list, [unittest.mock.call(timeout=0.25)] * 2)
                sleep.assert_not_called()
                play_movie.assert_called_once()
                self.assertEqual(play_movie.call_args.args[2], 0)

    def test_incomplete_inventory_allows_validated_welcome_to_play(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            welcome = root / "Welcome Clips"
            welcome.mkdir()
            clip = welcome / "welcome.mp4"
            clip.write_bytes(b"welcome")
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            show = movie(date="2026-12-15", startTime="20:05:00")
            class IncompleteWorker(InlineWorker):
                @property
                def snapshot(self):
                    fetched = super().snapshot
                    return player.WorkerSnapshot(fetched.schedule_json, fetched.schedule_at, fetched.settings_json, False)
            with (
                patch.object(player, "PlaybackWorker", IncompleteWorker),
                patch.object(player, "fetch_json", return_value={"timezone": "America/New_York", "shows": [show]}),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player.time, "time", return_value=datetime(2026, 12, 15, 20, 4, 30, tzinfo=TZ).timestamp()),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=30),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player, "wait_for_promo", side_effect=SystemExit),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
            ):
                def start_clip(controller, _path, record):
                    controller.process = unittest.mock.Mock(pid=1234)
                    record(1234)
                play_clip.side_effect = start_clip
                with self.assertRaises(SystemExit):
                    player.run(config)
                play_clip.assert_called_once()
                staged = play_clip.call_args.args[1]
                self.assertEqual(staged.path, clip)
                self.assertEqual(staged.verified_data, clip.read_bytes())
                self.assertEqual(json.loads((root / "promo-progress.json").read_text())["promoPid"], 1234)

    def test_generated_at_refresh_does_not_invalidate_lineup_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            show = movie(date="2026-12-15", startTime="20:05:00")
            counter = iter((1, 2))
            def fetch(*_args):
                return {"timezone": "America/New_York", "shows": [show], "generatedAt": next(counter)}
            with (
                patch.object(player, "fetch_json", side_effect=fetch),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player, "build_lineup", return_value=[]) as build,
                patch.object(player.time, "time", return_value=datetime(2026, 12, 15, 20, 3, tzinfo=TZ).timestamp()),
                patch.object(player.time, "sleep", side_effect=[None, SystemExit]),
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
            ):
                with self.assertRaises(SystemExit):
                    player.run(config)
                build.assert_called_once()

    def test_installer_sets_interactive_process_type_and_preserves_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "player"
            app.mkdir()
            shutil.copy(Path(__file__).with_name("install.sh"), app / "install.sh")
            config = app / "config.json"
            config.write_text('{"existing": true}\n')
            subprocess.run(
                ["sh", str(app / "install.sh")],
                env={**os.environ, "HOME": str(root)},
                check=True, capture_output=True, text=True,
            )
            plist = root / "Library/LaunchAgents/com.rgp.theater-player.plist"
            with plist.open("rb") as f:
                agent = plistlib.load(f)
            self.assertEqual(agent["ProcessType"], "Interactive")
            self.assertEqual(json.loads(config.read_text()), {"existing": True})

    def test_midnight_and_closures(self):
        show = movie()
        schedule = {"timezone": "America/New_York", "shows": [show]}
        self.assertEqual(player.active_show(schedule, {}, datetime(2026, 12, 16, 0, 15, tzinfo=TZ)), show)
        self.assertIsNone(player.active_show(schedule, {}, datetime(2026, 12, 16, 1, 30, tzinfo=TZ)))
        show["blockedByClosure"] = True
        self.assertIsNone(player.active_show(schedule, {}, datetime(2026, 12, 16, 0, 15, tzinfo=TZ)))

    def test_schedule_row_id_changes_do_not_change_show_identity(self):
        show = movie()
        self.assertEqual(player.show_key(show), player.show_key(movie(id="new-id")))
        self.assertNotEqual(player.show_key(show), player.show_key(movie(startTime="23:45:00")))
        self.assertNotEqual(player.show_key(show), player.show_key(movie(libraryId="tt7654321")))
        self.assertNotEqual(player.show_key(show), player.show_key(movie(date="2026-12-16")))

    def test_runtime_is_elapsed_time_across_dst(self):
        show = movie(date="2026-03-08", startTime="01:30:00", runtimeMin=120)
        start, end = player.show_window(show, "America/New_York")
        self.assertEqual(end.timestamp() - start.timestamp(), 120 * 60)
        self.assertEqual(end.hour, 4)

    def test_duplicate_and_empty_movies_are_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config = {"recursive_search": True, "media_extensions": [".mkv"]}
            first = folder / "[tt1234567] first.mkv"
            first.write_bytes(b"video")
            trailers = folder / "Trailers"
            trailers.mkdir()
            (trailers / "[tt1234567] Trailer.mkv").write_bytes(b"trailer")
            (trailers / "[tt1234567] Trailer.m3u").write_text("#EXTM3U\nmissing.mkv\n")
            self.assertEqual(player.find_movie_file(folder, "tt1234567", config), first)
            source = player.find_playback_source(folder, "tt1234567", config)
            self.assertEqual(source.media, first)
            second = folder / "[tt1234567] second.mkv"
            second.write_bytes(b"video")
            with self.assertRaisesRegex(ValueError, "Multiple files"):
                player.find_movie_file(folder, "tt1234567", config)
            second.unlink()
            first.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "empty"):
                player.find_movie_file(folder, "tt1234567", config)

    def test_check_reports_missing_file_without_starting_vlc(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config = {
                "movie_folder": str(folder), "vlc_executable": sys.executable,
                "schedule_url": "test", "schedule_timeout_seconds": 5,
                "recursive_search": True, "media_extensions": [".mkv"],
            }
            show = movie(date="2099-12-15")
            schedule = {"timezone": "America/New_York", "shows": [show]}
            with patch.object(player, "fetch_json", return_value=schedule), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(player.check_readiness(config), 1)
            self.assertIn("No file", output.getvalue())

    def test_vlc_uses_mac_compatible_options_and_resume_offset(self):
        config = {"vlc_executable": "/Applications/VLC.app/Contents/MacOS/VLC", "fullscreen": True}
        with patch.object(player.subprocess, "Popen") as popen:
            controller = player.VlcController(config)
            controller.play(player.PlaybackSource(media=Path("/movies/movie.mkv")), 90)
        args = popen.call_args.args[0]
        self.assertNotIn("--no-one-instance", args)
        self.assertIn("--start-time=90", args)
        self.assertIn("--audio-language=en", args)

    def test_observed_mode_is_opt_in_and_preserves_playlist_bounds(self):
        config = {"vlc_executable": "/vlc", "fullscreen": True, "experimental_observed_movies": True}
        source = player.PlaybackSource(Path("/movies/movie.mkv"), Path("/movies/movie.m3u"), 12.5, 90)
        with patch.object(player.subprocess, "Popen") as popen:
            controller = player.VlcController(config)
            controller.play(source, 42)
        args = popen.call_args.args[0]
        self.assertIn("observed_movie.py", args[1])
        self.assertEqual(args[2:], ["/movies/movie.mkv", "--start", "12.5", "--stop", "90", "--fullscreen"])
        self.assertTrue(controller.observed_movie)

    def test_unsafe_experimental_playback_and_shutdown_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for enabled in ({"experimental_observed_movies": True},
                            {"experimental_shutdown_enabled": True},
                            {"experimental_observed_movies": True, "experimental_shutdown_enabled": True}):
                with self.subTest(enabled=enabled):
                    path.write_text(json.dumps({"movie_folder": directory, **enabled}))
                    with self.assertRaisesRegex(ValueError, "disabled: video output is not verified"):
                        player.load_config(path)

    def test_playlist_preferred_over_movies_and_relative_path_is_resolved(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            movie_path = folder / "[tt1234567] Movie.mkv"
            movie_path.write_bytes(b"video")
            playlist = folder / "[tt1234567] Movie.m3u"
            playlist.write_text(
                "\ufeff#EXTM3U\n#EXTVLCOPT:start-time=12.5\n"
                "#EXTVLCOPT:stop-time=2918.5\n[tt1234567] Movie.mkv\n",
                encoding="utf-8",
            )
            config = {"recursive_search": True, "media_extensions": [".mkv"]}
            source = player.find_playback_source(folder, "tt1234567", config)
            self.assertEqual(source, player.PlaybackSource(movie_path, playlist, 12.5, 2918.5))
            with patch.object(player.subprocess, "Popen") as popen:
                player.VlcController({"vlc_executable": "/vlc", "fullscreen": True}).play(source)
            args = popen.call_args.args[0]
            self.assertNotIn("--start-time=12.5", args)
            self.assertNotIn("--stop-time=2918.5", args)
            self.assertEqual(args[-1], str(playlist))
            with patch.object(player.subprocess, "Popen") as popen:
                player.VlcController({"vlc_executable": "/vlc", "fullscreen": True}).play(source, 90)
                self.assertEqual(popen.call_args.args[0][-1], str(playlist))

    def test_playlist_errors_do_not_fall_back_to_movie(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] Movie.mkv").write_bytes(b"video")
            playlist = folder / "[tt1234567] Movie.m3u"
            config = {"recursive_search": True, "media_extensions": [".mkv"]}
            for contents in [
                "#EXTM3U\nmissing.mkv\n",
                "#EXTM3U\n#EXTVLCOPT:stop-time=nan\n[tt1234567] Movie.mkv\n",
                "#EXTM3U\n#EXTVLCOPT:stop-time=0\n[tt1234567] Movie.mkv\n",
                "#EXTM3U\n#EXTVLCOPT:volume=100\n[tt1234567] Movie.mkv\n",
                "#EXTM3U\n[tt1234567] Movie.mkv\n#EXTVLCOPT:stop-time=15\n",
                "#EXTM3U\n[tt1234567] Movie.mkv\n[tt1234567] Movie.mkv\n",
                "#EXTM3U\nhttps://example.com/movie.mkv\n",
                "#EXTM3U\nfile://remote.example/movie.mkv\n",
                "#EXTM3U\nfile:///movie.mkv?query=1\n",
                "#EXTM3U\nfile:///movie%ZZ.mkv\n",
                "#EXTM3U\nfile:///movie%00.mkv\n",
            ]:
                with self.subTest(contents=contents):
                    playlist.write_text(contents, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        player.find_playback_source(folder, "tt1234567", config)
            playlist.write_text("#EXTM3U\n[tt1234567] Movie.mkv\n")
            (folder / "[tt1234567] Movie.m3u8").write_text("#EXTM3U\n[tt1234567] Movie.mkv\n")
            with self.assertRaisesRegex(ValueError, "Multiple playlists"):
                player.find_playback_source(folder, "tt1234567", config)

    def test_playlist_accepts_encoded_local_file_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            media = folder / "[tt1234567] Movie #1.mkv"
            media.write_bytes(b"video")
            playlist = folder / "[tt1234567] Movie.m3u"
            for url in (media.as_uri(), media.as_uri().replace("file:///", "file://localhost/")):
                with self.subTest(url=url):
                    playlist.write_text(f"#EXTM3U\n#EXTVLCOPT:stop-time=90\n{url}\n", encoding="utf-8")
                    source = player.find_playback_source(
                        folder, "tt1234567", {"recursive_search": True, "media_extensions": [".mkv"]}
                    )
                    self.assertEqual(source, player.PlaybackSource(media, playlist, 0, 90))
                    with patch.object(player.subprocess, "Popen") as popen:
                        player.VlcController({"vlc_executable": "/vlc", "fullscreen": True}).play(source)
                    self.assertEqual(popen.call_args.args[0][-1], str(playlist))

    def test_playlist_supports_absolute_paths_and_reports_selection_in_check(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            media = folder / "movie.mkv"
            media.write_bytes(b"video")
            playlist = folder / "[tt1234567] Movie.m3u"
            playlist.write_text(f"#EXTM3U\n#EXTVLCOPT:stop-time=2918.5\n{media}\n")
            config = {
                "movie_folder": str(folder), "vlc_executable": sys.executable,
                "schedule_url": "test", "schedule_timeout_seconds": 5,
                "recursive_search": True, "media_extensions": [".mkv"],
            }
            schedule = {"timezone": "America/New_York", "shows": [movie(date="2099-12-15")]}
            with patch.object(player, "fetch_json", return_value=schedule), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(player.check_readiness(config), 0)
            self.assertIn(str(playlist), output.getvalue())
            self.assertIn(str(media), output.getvalue())
            self.assertIn("2918.5", output.getvalue())
            playlist.write_text("#EXTM3U\nmissing.mkv\n")
            with patch.object(player, "fetch_json", return_value=schedule), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(player.check_readiness(config), 1)
            self.assertIn("Playlist movie not found", output.getvalue())

    def test_late_start_playlist_starts_automatically(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "movie.mkv").write_bytes(b"video")
            (folder / "[tt1234567] Movie.m3u").write_text(
                "#EXTM3U\n#EXTVLCOPT:stop-time=40\nmovie.mkv\n"
            )
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            show = movie(date="2026-12-15", startTime="15:00:00")
            now = datetime(2026, 12, 15, 15, 1, tzinfo=TZ)
            schedule = {"timezone": "America/New_York", "shows": [show]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "now_in_timezone", return_value=now),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play", autospec=True) as play,
            ):
                play.side_effect = lambda controller, *_args: setattr(
                    controller, "process", unittest.mock.Mock(pid=1234)
                )
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_called_once()
            state = json.loads((folder / "player-state.json").read_text())
            self.assertEqual(state["status"], "playing")

    def test_interrupted_playlist_with_saved_offset_starts_automatically(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "movie.mkv").write_bytes(b"video")
            (folder / "[tt1234567] Movie.m3u").write_text(
                "#EXTM3U\n#EXTVLCOPT:start-time=5\n#EXTVLCOPT:stop-time=90\nmovie.mkv\n"
            )
            show = movie(date="2026-12-15", startTime="15:00:00")
            state_path = folder / "state.json"
            player.write_state(state_path, {"key": player.show_key(show), "status": "playing", "offset": 20})
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "state_file": str(state_path), "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            now = datetime(2026, 12, 15, 15, 1, tzinfo=TZ)
            schedule = {"timezone": "America/New_York", "shows": [show]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play", autospec=True) as play,
            ):
                play.side_effect = lambda controller, *_args: setattr(
                    controller, "process", unittest.mock.Mock(pid=1234)
                )
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_called_once()
            self.assertEqual(player.read_state(state_path)["status"], "playing")

    def test_loop_does_not_cut_movie_at_scheduled_end(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] movie.mkv").write_bytes(b"video")
            config = {
                "movie_folder": str(folder), "vlc_executable": sys.executable,
                "schedule_url": "test", "state_file": str(folder / "state.json"),
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }
            config_path = folder / "config.json"
            config_path.write_text(json.dumps(config))
            show = movie(date="2026-12-15", startTime="15:00:00", runtimeMin=1)
            schedule = {"timezone": "America/New_York", "shows": [show]}
            first = datetime(2026, 12, 15, 15, 0, 5, tzinfo=TZ)
            after_end = datetime(2026, 12, 15, 15, 2, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", side_effect=[schedule, {
                    "timezone": "America/New_York", "shows": [{**show, "id": "new-row-id"}],
                }]),
                patch.object(player, "now_in_timezone", side_effect=[first, after_end]),
                patch.object(player.time, "time", return_value=first.timestamp()),
                patch.object(player.time, "sleep", side_effect=[None, SystemExit]),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play", autospec=True) as play,
                patch.object(player.VlcController, "stop", autospec=True) as stop,
            ):
                def start(controller, path, offset):
                    controller.process = unittest.mock.Mock()
                    controller.process.pid = 123456
                    controller.process.poll.return_value = None
                play.side_effect = start
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                self.assertEqual(play.call_count, 1)
                stop.assert_not_called()

    def test_promo_clip_precedes_feature_and_feature_starts_after_clip(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trailers = folder / "Trailers"
            trailers.mkdir()
            trailer = trailers / "[tt7654321] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            movie_file = folder / "[tt1234567] Movie.mkv"
            movie_file.write_bytes(b"movie")
            playlist = folder / "[tt1234567] Movie.m3u"
            playlist.write_text("#EXTM3U\n#EXTVLCOPT:stop-time=90\n[tt1234567] Movie.mkv\n")
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable,
                "schedule_url": "test", "state_file": str(folder / "state.json"),
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            feature = movie(date="2026-12-15", startTime="20:05:00", runtimeMin=120)
            promoted = movie(
                date="2026-12-16", startTime="20:30:00", runtimeMin=120,
                libraryId="tt7654321", title="Promoted",
            )
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted]}
            schedule["trailerSettings"] = {"clips": [{
                "clipId": player.clip_identity(trailer), "state": "available",
                "childApproved": True, "disabled": False,
            }]}
            before_show = datetime(2026, 12, 15, 20, 3, 30, tzinfo=TZ)
            after_show = datetime(2026, 12, 15, 22, 5, 1, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player.time, "time", return_value=before_show.timestamp()) as clock,
                patch.object(player.time, "sleep") as sleep,
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=90),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player, "wait_for_promo", side_effect=lambda _process: player.time.sleep(0.25)),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                def start_clip(controller, path, _record):
                    controller.process = unittest.mock.Mock()
                    controller.process.pid = 1234
                    controller.process.returncode = 0
                    controller.process.poll.side_effect = [None, 0]

                def start_movie(controller, source, offset):
                    controller.process = unittest.mock.Mock()
                    controller.process.pid = 5678

                play_clip.side_effect = start_clip
                play_movie.side_effect = start_movie
                waits = 0
                def advance(_seconds):
                    nonlocal waits
                    waits += 1
                    if clock.return_value == before_show.timestamp():
                        clock.return_value = after_show.timestamp()
                    elif waits >= 3:
                        raise SystemExit
                sleep.side_effect = advance
                with self.assertRaises(SystemExit):
                    player.run(config_path)
            play_clip.assert_called_once()
            staged = play_clip.call_args.args[1]
            self.assertEqual(staged.path, trailer)
            self.assertEqual(staged.verified_data, trailer.read_bytes())
            play_movie.assert_called_once()
            self.assertEqual(play_movie.call_args.args[1].media, movie_file)
            self.assertEqual(play_movie.call_args.args[1].playlist, playlist)
            self.assertEqual(play_movie.call_args.args[2], 0)

    def test_trailer_starts_when_poll_misses_its_exact_planned_start(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trailers = folder / "Trailers"
            trailers.mkdir()
            trailer = trailers / "[tt7654321] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 10, "schedule_timeout_seconds": 1,
            }))
            feature = movie(date="2026-12-15", startTime="20:10:00")
            promoted = movie(date="2026-12-16", startTime="20:30:00", libraryId="tt7654321")
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted]}
            now = datetime(2026, 12, 15, 20, 8, 31, tzinfo=TZ)
            schedule["trailerSettings"] = {"clips": [{
                "clipId": player.clip_identity(trailer), "state": "available",
                "childApproved": True, "disabled": False,
            }]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=89),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player, "wait_for_promo", side_effect=SystemExit),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
            ):
                def start_clip(controller, _path, _record):
                    controller.process = unittest.mock.Mock(pid=1234)
                play_clip.side_effect = start_clip
                with self.assertRaises(SystemExit):
                    player.run(config_path)
            play_clip.assert_called_once()
            staged = play_clip.call_args.args[1]
            self.assertEqual(staged.path, trailer)
            self.assertEqual(staged.verified_data, trailer.read_bytes())

    def test_trailer_never_starts_if_cutoff_passes_during_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trailers = folder / "Trailers"; trailers.mkdir()
            trailer = trailers / "[tt7654321] Trailer.mp4"; trailer.write_bytes(b"trailer")
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 10, "schedule_timeout_seconds": 1,
            }))
            feature = movie(date="2026-12-15", startTime="20:10:00")
            promoted = movie(date="2026-12-16", startTime="20:30:00", libraryId="tt7654321")
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted],
                        "trailerSettings": {"clips": [{
                            "clipId": player.clip_identity(trailer), "state": "available",
                            "childApproved": True, "disabled": False,
                        }]}}
            before = datetime(2026, 12, 15, 20, 8, 58, tzinfo=TZ).timestamp()
            cutoff = datetime(2026, 12, 15, 20, 8, 59, tzinfo=TZ).timestamp()
            original_fingerprint = player.clip_fingerprint
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player.time, "time", return_value=before) as clock,
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=62),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
                patch.object(player.PromoProgress, "mark_started", autospec=True) as mark,
                patch.object(player, "clip_fingerprint", wraps=original_fingerprint) as fingerprint,
            ):
                calls = 0
                def fingerprint_and_advance(path):
                    nonlocal calls
                    calls += 1
                    result = original_fingerprint(path)
                    if calls == 3:
                        clock.return_value = cutoff
                    return result
                fingerprint.side_effect = fingerprint_and_advance
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play_clip.assert_not_called()
                mark.assert_not_called()

    def test_replaced_clip_is_not_launched_from_stale_worker_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trailers = root / "Trailers"; trailers.mkdir()
            trailer = trailers / "[tt7654321] Trailer.mp4"; trailer.write_bytes(b"approved")
            feature = movie(date="2026-12-15", startTime="20:05:00")
            promoted = movie(date="2026-12-16", startTime="20:30:00", libraryId="tt7654321")
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted],
                        "trailerSettings": {"clips": [{
                            "clipId": player.clip_identity(trailer), "state": "available",
                            "childApproved": True, "disabled": False,
                        }]}}
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            class ReplacingWorker(InlineWorker):
                def __setattr__(self, name, value):
                    super().__setattr__(name, value)
                    if name == "request" and value is not None and self.plan and self.plan.clips:
                        stat = trailer.stat()
                        replacement = trailer.with_name("replacement.mp4")
                        replacement.write_bytes(b"replaced")
                        os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                        replacement.replace(trailer)
            now = datetime(2026, 12, 15, 20, 3, 30, tzinfo=TZ).timestamp()
            with (
                patch.object(player, "PlaybackWorker", ReplacingWorker),
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "apply_trailer_settings"),
                patch.object(player.time, "time", return_value=now),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=90),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player, "wait_for_promo", side_effect=lambda _process: player.time.sleep(0.25)),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config)
                play_clip.assert_not_called()

    def test_promo_overrun_does_not_start_a_closed_show(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clip = root / "welcome.mp4"; clip.write_bytes(b"clip")
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            show = movie(date="2026-12-15", startTime="20:05:00")
            before = datetime(2026, 12, 15, 20, 3, 30, tzinfo=TZ).timestamp()
            after = datetime(2026, 12, 15, 20, 6, 0, tzinfo=TZ).timestamp()
            lineup = [player.PromoClip(path=clip, duration=90, kind="welcome")]
            with (
                patch.object(player, "fetch_json") as fetch,
                patch.object(player, "build_lineup", return_value=lineup),
                patch.object(player.time, "time", return_value=before) as clock,
                patch.object(player.time, "sleep") as sleep,
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player, "wait_for_promo", side_effect=lambda _process: player.time.sleep(0.25)),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                fetch.side_effect = lambda *_args: {
                    "timezone": "America/New_York",
                    "shows": [{**show, "blockedByClosure": clock.return_value == after}],
                }
                def start_clip(controller, _path, _record):
                    controller.process = unittest.mock.Mock(pid=1234, returncode=0)
                    controller.process.poll.return_value = 0
                play_clip.side_effect = start_clip
                def advance(_seconds):
                    if clock.return_value == before:
                        clock.return_value = after
                    else:
                        raise SystemExit
                sleep.side_effect = advance
                with self.assertRaises(SystemExit):
                    player.run(config)
                play_clip.assert_called_once()
                play_movie.assert_not_called()

    def test_restart_after_promo_keeps_queued_movie_past_scheduled_end(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            movie_file = root / "[tt1234567] Movie.mkv"; movie_file.write_bytes(b"movie")
            show = movie(date="2026-12-15", startTime="20:05:00")
            progress = player.PromoProgress(root / "promo-progress.json")
            progress.set_promo(player.show_key(show), 98765)
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            after = datetime(2026, 12, 16, 0, 6, tzinfo=TZ).timestamp()
            with (
                patch.object(player, "fetch_json", return_value={"timezone": "America/New_York", "shows": [show]}),
                patch.object(player, "process_exists", return_value=False),
                patch.object(player.time, "time", return_value=after),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                def start_movie(controller, _source, _offset):
                    controller.process = unittest.mock.Mock(pid=1234)
                play_movie.side_effect = start_movie
                with self.assertRaises(SystemExit):
                    player.run(config)
                self.assertEqual(play_movie.call_args.args[2], 0)
                self.assertIsNone(player.PromoProgress(root / "promo-progress.json").promo_target)

    def test_delayed_movie_recovery_uses_saved_offset_after_scheduled_end(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            show = movie(date="2026-12-15", startTime="20:05:00")
            player.write_state(root / "player-state.json", {
                "key": player.show_key(show), "status": "playing",
                "offset": 43, "promoDelayed": True,
            })
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            after = datetime(2026, 12, 16, 2, 6, tzinfo=TZ).timestamp()
            with (
                patch.object(player, "fetch_json", return_value={"timezone": "America/New_York", "shows": [show]}),
                patch.object(player.time, "time", return_value=after),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                def start_movie(controller, _source, _offset):
                    controller.process = unittest.mock.Mock(pid=1234)
                play_movie.side_effect = start_movie
                with self.assertRaises(SystemExit):
                    player.run(config)
                self.assertEqual(play_movie.call_args.args[2], 43)

    def test_restart_after_completed_show_does_not_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] movie.mkv").write_bytes(b"video")
            show = movie(date="2026-12-15", startTime="15:00:00")
            state_path = folder / "state.json"
            player.write_state(state_path, {"key": "old-row-id" + player.show_key(show), "status": "completed"})
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "state_file": str(state_path), "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            schedule = {"timezone": "America/New_York", "shows": [{**show, "id": "new-row-id"}]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "now_in_timezone", return_value=datetime(2026, 12, 15, 15, 10, tzinfo=TZ)),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play") as play,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_not_called()

    def test_interrupted_show_resumes_saved_position_after_scheduled_end(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] movie.mkv").write_bytes(b"video")
            show = movie(date="2026-12-15", startTime="15:00:00", runtimeMin=1)
            state_path = folder / "state.json"
            player.write_state(state_path, {"key": player.show_key(show), "status": "playing", "offset": 42})
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "state_file": str(state_path), "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            schedule = {"timezone": "America/New_York", "shows": [show]}
            now = datetime(2026, 12, 15, 15, 2, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play", autospec=True) as play,
            ):
                def start(controller, path, offset):
                    controller.process = unittest.mock.Mock()
                    controller.process.pid = 123456
                play.side_effect = start
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                self.assertEqual(play.call_args.args[2], 42)

    def test_existing_orphan_vlc_blocks_duplicate_playback(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            show = movie(date="2026-12-15", startTime="15:00:00")
            state_path = folder / "state.json"
            player.write_state(state_path, {"key": player.show_key(show), "status": "playing", "offset": 42, "pid": 123456})
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "state_file": str(state_path), "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            schedule = {"timezone": "America/New_York", "shows": [show]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "process_exists", return_value=True),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play") as play,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_not_called()

    def test_unknown_runtime_movie_starts_at_scheduled_time_once(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            show = movie(date="2026-12-15", startTime="15:00:00", runtimeMin=None, endTime="18:00:00")
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            schedule = {"timezone": "America/New_York", "shows": [show]}
            now = datetime(2026, 12, 15, 15, 0, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play", autospec=True) as play,
            ):
                def start(controller, path, offset):
                    controller.process = unittest.mock.Mock(pid=1234)
                play.side_effect = start
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_called_once()

    def test_unknown_runtime_restart_and_closure_are_bounded(self):
        scenarios = (
            ("completed", 600, False, False),
            ("playing", 1800, False, True),
            ("playing", 7200, False, False),
            ("playing", 300, True, False),
            (None, 900, False, False),
        )
        for status, elapsed, closed, starts in scenarios:
            with self.subTest(status=status, elapsed=elapsed, closed=closed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "[tt1234567] Movie.mkv").write_bytes(b"movie")
                show = movie(date="2026-12-15", startTime="15:00:00",
                             runtimeMin=None, blockedByClosure=closed)
                if status:
                    player.write_state(root / "player-state.json", {
                        "key": player.show_key(show), "status": status, "offset": 42,
                    })
                config = root / "config.json"
                config.write_text(json.dumps({
                    "movie_folder": str(root), "vlc_executable": sys.executable,
                    "schedule_url": "test", "poll_seconds": 1,
                }))
                start = datetime(2026, 12, 15, 15, 0, tzinfo=TZ).timestamp()
                with (
                    patch.object(player, "fetch_json", return_value={"shows": [show]}),
                    patch.object(player.time, "time", return_value=start + elapsed),
                    patch.object(player.time, "sleep", side_effect=SystemExit),
                    patch.object(player.signal, "signal"),
                    patch.object(player.PlaybackOverlay, "update"),
                    patch.object(player.VlcController, "play", autospec=True) as play_movie,
                ):
                    play_movie.side_effect = lambda controller, *_args: setattr(
                        controller, "process", unittest.mock.Mock(pid=1234))
                    with self.assertRaises(SystemExit):
                        player.run(config)
                    self.assertEqual(play_movie.call_count, int(starts))
                    if starts:
                        self.assertEqual(play_movie.call_args.args[2], 42)

    def test_unknown_runtime_start_ledger_prevents_replay_after_state_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            show = movie(date="2026-12-15", startTime="15:00:00", runtimeMin=None)
            start = datetime(2026, 12, 15, 15, 0, tzinfo=TZ).timestamp()
            state_path = root / "player-state.json"
            player.write_state(state_path, {"key": "another-show", "status": "completed"})
            player.write_state(state_path.with_name(state_path.name + ".unknown-starts.json"), {
                player.show_key(show): start,
            })
            config = root / "config.json"
            config.write_text(json.dumps({
                "movie_folder": str(root), "vlc_executable": sys.executable,
                "schedule_url": "test", "poll_seconds": 1,
            }))
            with (
                patch.object(player, "fetch_json", return_value={"shows": [show]}),
                patch.object(player.time, "time", return_value=start + 300),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play") as play_movie,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config)
                play_movie.assert_not_called()

    def test_offline_start_without_cached_schedule_does_not_play(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            with (
                patch.object(player, "fetch_json", side_effect=OSError("offline")),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play") as play,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_not_called()

    def test_second_player_instance_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_path = folder / "config.json"
            state_path = folder / "state.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": sys.executable, "schedule_url": "test",
                "state_file": str(state_path),
            }))
            with state_path.with_name("state.json.lock").open("a") as lock:
                player.fcntl.flock(lock, player.fcntl.LOCK_EX | player.fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError, "already running"):
                    player.run(config_path)

    def test_scheduled_show_launches_and_stops_owned_process(self):
        now = datetime.now(TZ)
        show = movie(date=now.strftime("%Y-%m-%d"), startTime=now.strftime("%H:%M:00"), runtimeMin=120)
        schedule = json.dumps({"timezone": "America/New_York", "shows": [show]}).encode()

        class ScheduleHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(schedule)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScheduleHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                marker = folder / "started"
                (folder / "[tt1234567] movie.mkv").write_bytes(b"video")
                fake_vlc = folder / "vlc"
                fake_vlc.write_text(
                    f"#!{sys.executable}\nimport pathlib, sys, time\n"
                    "if '--no-one-instance' in sys.argv:\n    sys.exit(1)\n"
                    f"pathlib.Path({str(marker)!r}).write_text('started')\n"
                    "time.sleep(60)\n"
                )
                fake_vlc.chmod(0o755)
                config_path = folder / "config.json"
                config_path.write_text(json.dumps({
                    "movie_folder": str(folder), "vlc_executable": str(fake_vlc),
                    "schedule_url": f"http://127.0.0.1:{server.server_port}/",
                    "poll_seconds": 1, "schedule_timeout_seconds": 1,
                }))
                proc = subprocess.Popen(
                    [sys.executable, "-B", str(Path(player.__file__)), "--config", str(config_path)],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )
                try:
                    deadline = time.monotonic() + 8
                    while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(marker.exists(), "Scheduled VLC process did not start")
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    output, _ = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, output.decode())
                state = json.loads((folder / "player-state.json").read_text())
                self.assertEqual(state["status"], "playing")
                self.assertFalse(player.process_exists(state["pid"]))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
