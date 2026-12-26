import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from camera_snapshots import CameraSnapshots, NoRedirect, clean_staging, latest_snapshot, prune_snapshots, slot_for


ZONE = ZoneInfo("America/New_York")


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = datetime(2026, 12, 26, 10, 5, 0, tzinfo=ZONE)
        self.process = Mock()
        self.process.poll.return_value = None
        self.capture = Mock(side_effect=lambda path, title, tz: path.write_bytes(b"jpeg"))
        self.upload = Mock()
        with patch("camera_snapshots.threading.Thread.start"):
            self.camera = CameraSnapshots({
                "camera_snapshot_folder": str(self.root),
                "camera_timezone": "America/New_York",
                "camera_upload_url": "https://example.test/snapshot",
            }, self.capture, self.upload)

    def test_exact_capture_slots_and_no_backfill(self):
        for minute in range(60):
            now = self.now.replace(minute=minute)
            self.assertEqual(slot_for(now.timestamp(), "America/New_York") is not None,
                             minute in (5, 20, 35, 50))
        self.assertIsNone(slot_for((self.now + timedelta(seconds=16)).timestamp(), "America/New_York"))

    def test_captures_only_during_movie_and_once_per_slot(self):
        self.camera._tick(self.now.timestamp())
        self.capture.assert_not_called()
        next_slot = self.now + timedelta(minutes=15)
        self.camera.set_movie("key", "Movie", self.process)
        self.camera._tick(next_slot.timestamp())
        self.camera._tick(next_slot.timestamp() + 1)
        self.capture.assert_called_once()
        self.upload.assert_called_once()
        self.assertTrue(Path(self.camera.latest()).is_file())
        self.assertEqual(Path(self.camera.latest()).stat().st_mode & 0o777, 0o600)
        self.process.poll.return_value = 0
        self.camera._tick((next_slot + timedelta(minutes=15)).timestamp())
        self.capture.assert_called_once()

    def test_movie_changed_during_capture_discards_image(self):
        self.camera.set_movie("first", "Movie", self.process)

        def capture(path, title, tz):
            path.write_bytes(b"jpeg")
            self.camera.set_movie("second", "Another", self.process)

        self.camera.capture = capture
        with self.assertLogs(level="WARNING"):
            self.camera._tick(self.now.timestamp())
        self.assertEqual(list(self.root.iterdir()), [])
        self.upload.assert_not_called()

    def test_existing_slot_is_not_overwritten_after_restart(self):
        destination = self.root / self.now.strftime("snapshot_%Y%m%dT%H%M%S_%z.jpg")
        destination.write_bytes(b"earlier")
        self.camera.set_movie("key", "Movie", self.process)
        with self.assertLogs(level="WARNING"):
            self.camera._tick(self.now.timestamp())
        self.capture.assert_not_called()
        self.assertEqual(destination.read_bytes(), b"earlier")

    def test_fall_back_hour_has_distinct_slots(self):
        first = datetime(2026, 11, 1, 1, 5, tzinfo=ZONE, fold=0)
        second = first.replace(fold=1)
        self.assertNotEqual(slot_for(first.timestamp(), "America/New_York").utcoffset(),
                            slot_for(second.timestamp(), "America/New_York").utcoffset())

    def test_upload_failure_preserves_local_snapshot(self):
        self.camera.set_movie("key", "Movie", self.process)
        self.upload.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            self.camera._tick(self.now.timestamp())
        self.assertTrue(Path(self.camera.latest()).exists())

    def test_capture_failure_cleans_private_staging(self):
        self.camera.set_movie("key", "Movie", self.process)
        self.capture.side_effect = OSError("camera disconnected")
        with self.assertRaises(OSError):
            self.camera._tick(self.now.timestamp())
        self.assertEqual(list(self.root.iterdir()), [])
        self.upload.assert_not_called()

    def test_retention_and_latest_only_touch_managed_regular_files(self):
        old = self.now - timedelta(days=91)
        recent = self.now - timedelta(days=1)
        old_file = self.root / old.strftime("snapshot_%Y%m%dT%H%M%S_%z.jpg")
        new_file = self.root / recent.strftime("snapshot_%Y%m%dT%H%M%S_%z.jpg")
        unrelated = self.root / "other.jpg"
        for path in (old_file, new_file, unrelated):
            path.write_bytes(b"data")
        link = self.root / (old - timedelta(days=1)).strftime("snapshot_%Y%m%dT%H%M%S_%z.jpg")
        link.symlink_to(unrelated)
        prune_snapshots(self.root, self.now.timestamp())
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(link.is_symlink())
        self.assertEqual(latest_snapshot(self.root), str(new_file))

    def test_stopped_worker_never_captures(self):
        self.camera.set_movie("key", "Movie", self.process)
        self.camera.stop_event.set()
        self.camera._tick(self.now.timestamp())
        self.capture.assert_not_called()

    def test_stale_staging_cleaned_without_touching_unrelated_directory(self):
        stage = self.root / ".camera-stage-abcdefgh"
        stage.mkdir()
        (stage / "frame.jpg").write_bytes(b"private")
        other = self.root / "other"
        other.mkdir()
        os.utime(stage, (self.now.timestamp() - 86401,) * 2)
        clean_staging(self.root, self.now.timestamp())
        self.assertFalse(stage.exists())
        self.assertTrue(other.exists())

    def test_close_terminates_running_helper(self):
        child = Mock()
        child.poll.return_value = None
        self.camera.child = child
        self.camera.thread = Mock()
        self.camera.thread.is_alive.return_value = False
        self.camera.close()
        child.terminate.assert_called_once()
        self.assertTrue(self.camera.stop_event.is_set())
        self.camera.thread.join.assert_called_once_with(timeout=3)

    def test_upload_has_token_and_rejects_redirects(self):
        self.camera.config["player_sync_token"] = "test-token"
        image = self.root / "image.jpg"
        image.write_bytes(b"jpeg")
        response = Mock()
        response.status = 204
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = context
        with patch("camera_snapshots.build_opener", return_value=opener) as factory:
            self.camera._upload(image, self.now)
        self.assertIs(factory.call_args.args[0], NoRedirect)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(request.get_header("X-capture-slot"), self.now.isoformat())
        handler = NoRedirect()
        self.assertIsNone(handler.redirect_request(Request("https://example.test"), None, 302,
                                                    "Found", {}, "https://other.test"))


if __name__ == "__main__":
    unittest.main()
