import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


spec = importlib.util.spec_from_file_location(
    "libvlc_preview", Path(__file__).with_name("libvlc-playback-preview.py")
)
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)


class PreviewTests(unittest.TestCase):
    def run_preview(self, events, *args):
        callbacks = {}
        library = MagicMock()
        library.libvlc_new.return_value = 1
        library.libvlc_media_new_path.return_value = 2
        library.libvlc_media_player_new_from_media.return_value = 3
        library.libvlc_media_player_event_manager.return_value = 4
        library.libvlc_event_attach.side_effect = lambda _, kind, callback, context: (
            callbacks.update({kind: callback}) or 0
        )

        def play(_):
            for kind in events:
                callbacks[kind](None, None)
            return 0

        library.libvlc_media_player_play.side_effect = play
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "movie.mp4"
            path.touch()
            output = io.StringIO()
            with patch.object(sys, "argv", ["preview", str(path), "--stop", "8", *args]), \
                 patch.object(preview.ctypes, "CDLL", return_value=library), \
                 patch.object(preview.signal, "signal"), contextlib.redirect_stdout(output):
                result = preview.main()
        return result, output.getvalue(), library

    def test_playing_then_end_reports_only_observed_end(self):
        result, output, library = self.run_preview([0x104, 0x109, 0x106])
        self.assertEqual(result, 0)
        self.assertIn("Observed natural end: True", output)
        self.assertIn("no shutdown is performed", output)
        library.libvlc_media_player_stop.assert_called()

    def test_stopped_or_error_does_not_report_natural_end(self):
        for events, expected in (([0x104, 0x106], 0), ([0x104, 0x10A], 1),
                                 ([0x104, 0x109, 0x10A], 1)):
            with self.subTest(events=events):
                result, output, _ = self.run_preview(events)
                self.assertEqual(result, expected)
                self.assertIn("Observed natural end: False", output)

    def test_requested_interruption_is_not_a_natural_end(self):
        result, output, _ = self.run_preview([0x104], "--interrupt-after", "0")
        self.assertEqual(result, 0)
        self.assertIn("Observed: interrupted", output)
        self.assertIn("Observed natural end: False", output)


if __name__ == "__main__":
    unittest.main()
