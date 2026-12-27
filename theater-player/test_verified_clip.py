import hashlib
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from theater_player import PromoClip, VlcController
from verified_clip import MAX_CLIP_BYTES, VerifiedClipServer, load_verified_clip


class VerifiedClipTests(unittest.TestCase):
    def test_verified_data_is_immutable_after_source_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mp4"
            original = b"approved clip"
            path.write_bytes(original)
            identity = hashlib.sha256(original).hexdigest()
            data = load_verified_clip(path, identity)
            path.write_bytes(b"replacement")
            server = VerifiedClipServer(data, ".mp4")
            try:
                with urlopen(server.url, timeout=2) as response:
                    self.assertEqual(response.read(), original)
                with self.assertRaises(ValueError):
                    load_verified_clip(path, identity)
            finally:
                server.close()

    def test_http_seeking_and_unrecognised_routes(self):
        server = VerifiedClipServer(b"0123456789", ".mp4")
        try:
            with urlopen(Request(server.url, headers={"Range": "bytes=3-5"}), timeout=2) as response:
                self.assertEqual(response.status, 206)
                self.assertEqual(response.headers["Content-Range"], "bytes 3-5/10")
                self.assertEqual(response.read(), b"345")
            with urlopen(Request(server.url, headers={"Range": "bytes=-2"}), timeout=2) as response:
                self.assertEqual(response.read(), b"89")
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(server.url, headers={"Range": "bytes=10-"}), timeout=2)
            self.assertEqual(error.exception.code, 416)
            with self.assertRaises(HTTPError) as error:
                urlopen(server.url.rsplit("/", 1)[0] + "/wrong.mp4", timeout=2)
            self.assertEqual(error.exception.code, 404)
        finally:
            server.close()

    def test_symlink_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mp4"
            path.write_bytes(b"approved")
            link = path.with_name("link.mp4")
            link.symlink_to(path)
            with self.assertRaises(OSError):
                load_verified_clip(link, hashlib.sha256(b"approved").hexdigest())

    def test_empty_and_oversized_clips_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mp4"
            path.touch()
            with self.assertRaisesRegex(ValueError, "empty or exceeds"):
                load_verified_clip(path, "a" * 64)
            with path.open("wb") as file:
                file.truncate(MAX_CLIP_BYTES + 1)
            with self.assertRaisesRegex(ValueError, "empty or exceeds"):
                load_verified_clip(path, "a" * 64)

    def test_controller_records_pid_before_launch_and_serves_verified_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            executable = root / "fake-vlc"
            executable.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\nfrom pathlib import Path\nfrom urllib.request import urlopen\n"
                f"Path({str(output)!r}).write_bytes(urlopen(sys.argv[-1], timeout=2).read())\n"
            )
            executable.chmod(0o755)
            controller = VlcController({"vlc_executable": str(executable), "fullscreen": False})
            clip = PromoClip(root / "trailer.mp4", 1, "trailer", verified_data=b"verified")
            recorded = []

            def record(pid):
                self.assertFalse(output.exists())
                recorded.append(pid)

            try:
                controller.play_clip(clip, record)
                self.assertEqual(controller.process.wait(timeout=5), 0)
                self.assertEqual(recorded, [controller.process.pid])
                self.assertEqual(output.read_bytes(), b"verified")
            finally:
                controller.stop()

            def reject(_pid):
                raise OSError("progress could not be saved")

            output.unlink()
            with self.assertRaisesRegex(OSError, "progress could not be saved"):
                controller.play_clip(clip, reject)
            self.assertFalse(output.exists())
            self.assertIsNone(controller.process)
            self.assertIsNone(controller.clip_server)


if __name__ == "__main__":
    unittest.main()
