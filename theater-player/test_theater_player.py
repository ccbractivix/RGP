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


def movie(**changes):
    show = {
        "id": 1, "date": "2026-12-15", "startTime": "23:30:00",
        "endTime": "01:30:00", "runtimeMin": 120,
        "libraryId": "tt1234567", "title": "Movie", "blockedByClosure": False,
    }
    show.update(changes)
    return show


class PlayerTests(unittest.TestCase):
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
                "movie_folder": str(folder), "vlc_executable": "/bin/true",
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
                with self.assertRaisesRegex(ValueError, "operator review"):
                    player.VlcController({"vlc_executable": "/vlc", "fullscreen": True}).play(source, 90)
                popen.assert_not_called()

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
                "movie_folder": str(folder), "vlc_executable": "/bin/true",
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

    def test_late_start_playlist_requires_review_without_launching(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "movie.mkv").write_bytes(b"video")
            (folder / "[tt1234567] Movie.m3u").write_text(
                "#EXTM3U\n#EXTVLCOPT:stop-time=40\nmovie.mkv\n"
            )
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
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
                patch.object(player.VlcController, "play") as play,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_not_called()
            state = json.loads((folder / "player-state.json").read_text())
            self.assertEqual(state["status"], "needs_review")

    def test_interrupted_playlist_with_saved_offset_requires_review(self):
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
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
                "state_file": str(state_path), "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            now = datetime(2026, 12, 15, 15, 1, tzinfo=TZ)
            schedule = {"timezone": "America/New_York", "shows": [show]}
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.VlcController, "play") as play,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config_path)
                play.assert_not_called()
            self.assertEqual(player.read_state(state_path)["status"], "needs_review")

    def test_loop_does_not_cut_movie_at_scheduled_end(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] movie.mkv").write_bytes(b"video")
            config = {
                "movie_folder": str(folder), "vlc_executable": "/bin/true",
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
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": "/bin/true",
                "schedule_url": "test", "state_file": str(folder / "state.json"),
                "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            feature = movie(date="2026-12-15", startTime="20:05:00", runtimeMin=120)
            promoted = movie(
                date="2026-12-16", startTime="20:30:00", runtimeMin=120,
                libraryId="tt7654321", title="Promoted",
            )
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted]}
            before_show = datetime(2026, 12, 15, 20, 4, 59, tzinfo=TZ)
            after_show = datetime(2026, 12, 15, 20, 5, 1, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.time, "time", side_effect=[
                    before_show.timestamp(), before_show.timestamp(),
                    after_show.timestamp(), after_show.timestamp(),
                ]),
                patch.object(player.time, "sleep", side_effect=[None, None, SystemExit]),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=0.5),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                def start_clip(controller, path):
                    controller.process = unittest.mock.Mock()
                    controller.process.pid = 1234
                    controller.process.returncode = 0
                    controller.process.poll.side_effect = [None, 0]

                def start_movie(controller, source, offset):
                    controller.process = unittest.mock.Mock()
                    controller.process.pid = 5678

                play_clip.side_effect = start_clip
                play_movie.side_effect = start_movie
                with self.assertRaises(SystemExit):
                    player.run(config_path)
            play_clip.assert_called_once_with(unittest.mock.ANY, trailer)
            play_movie.assert_called_once()
            self.assertEqual(play_movie.call_args.args[1].media, movie_file)

    def test_trailer_starts_when_poll_misses_its_exact_planned_start(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trailers = folder / "Trailers"
            trailers.mkdir()
            trailer = trailers / "[tt7654321] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": "/bin/true",
                "schedule_url": "test", "poll_seconds": 10, "schedule_timeout_seconds": 1,
            }))
            feature = movie(date="2026-12-15", startTime="20:05:00")
            promoted = movie(date="2026-12-16", startTime="20:30:00", libraryId="tt7654321")
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted]}
            now = datetime(2026, 12, 15, 20, 4, 31, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player.time, "time", return_value=now.timestamp()),
                patch.object(player.time, "sleep", side_effect=SystemExit),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=30),
                patch.object(player.PlaybackOverlay, "update"),
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
            ):
                with self.assertRaises(SystemExit):
                    player.run(config_path)
            play_clip.assert_called_once_with(unittest.mock.ANY, trailer)

    def test_up_next_stays_visible_during_overrunning_trailer_then_hides_for_movie(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trailers = folder / "Trailers"
            trailers.mkdir()
            trailer = trailers / "[tt7654321] Trailer.mp4"
            trailer.write_bytes(b"trailer")
            (folder / "[tt1234567] Movie.mkv").write_bytes(b"movie")
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": "/bin/true",
                "schedule_url": "test", "poll_seconds": 1, "schedule_timeout_seconds": 1,
            }))
            feature = movie(date="2026-12-15", startTime="20:05:00", title="Feature")
            promoted = movie(date="2026-12-16", startTime="20:30:00",
                             libraryId="tt7654321", title="Promoted",
                             posterUrl="https://example.com/promoted.jpg")
            schedule = {"timezone": "America/New_York", "shows": [feature, promoted]}
            before = datetime(2026, 12, 15, 20, 4, 59, tzinfo=TZ)
            after = datetime(2026, 12, 15, 20, 5, 1, tzinfo=TZ)
            with (
                patch.object(player, "fetch_json", return_value=schedule),
                patch.object(player, "timestamp_in_timezone", side_effect=[before, after, after]),
                patch.object(player.time, "sleep", side_effect=[None, None, SystemExit]),
                patch.object(player.signal, "signal"),
                patch.object(player.DurationCache, "duration", return_value=0.5),
                patch.object(player.PlaybackOverlay, "update", autospec=True) as update,
                patch.object(player.VlcController, "play_clip", autospec=True) as play_clip,
                patch.object(player.VlcController, "play", autospec=True) as play_movie,
            ):
                def start_clip(controller, path):
                    controller.process = unittest.mock.Mock(pid=1234, returncode=0)
                    controller.process.poll.side_effect = [None, 0]

                def start_movie(controller, source, offset):
                    controller.process = unittest.mock.Mock(pid=5678)

                play_clip.side_effect = start_clip
                play_movie.side_effect = start_movie
                with self.assertRaises(SystemExit):
                    player.run(config_path)
            self.assertEqual(update.call_args_list[0].args[1]["title"], "Feature")
            self.assertEqual(update.call_args_list[1].args[1]["title"], "Feature")
            self.assertEqual(update.call_args_list[1].args[2],
                             {"title": "Promoted", "showing": "Next Showing: Wednesday 8:30 PM",
                              "libraryId": "tt7654321", "posterUrl": "https://example.com/promoted.jpg"})
            self.assertEqual(update.call_args_list[1].args[1]["startsAt"],
                             datetime(2026, 12, 15, 20, 5, tzinfo=TZ).timestamp())
            self.assertEqual(len(update.call_args_list[-1].args), 1)
            play_movie.assert_called_once()

    def test_restart_after_completed_show_does_not_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "[tt1234567] movie.mkv").write_bytes(b"video")
            show = movie(date="2026-12-15", startTime="15:00:00")
            state_path = folder / "state.json"
            player.write_state(state_path, {"key": "old-row-id" + player.show_key(show), "status": "completed"})
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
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
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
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
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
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

    def test_offline_start_without_cached_schedule_does_not_play(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_path = folder / "config.json"
            config_path.write_text(json.dumps({
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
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
                "movie_folder": str(folder), "vlc_executable": "/bin/true", "schedule_url": "test",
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
