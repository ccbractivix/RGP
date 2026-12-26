import contextlib
import io
import itertools
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import observed_movie


class ObservedMovieTests(unittest.TestCase):
    def run_movie(self, events, duration=1000, position=0, *arguments):
        callbacks = {}
        library = MagicMock()
        library.libvlc_new.return_value = 1
        library.libvlc_media_new_path.return_value = 2
        library.libvlc_media_player_new_from_media.return_value = 3
        library.libvlc_media_player_event_manager.return_value = 4
        library.libvlc_media_player_get_length.return_value = duration
        library.libvlc_media_player_get_time.return_value = position
        library.libvlc_event_attach.side_effect = lambda _, kind, callback, context: (
            callbacks.update({kind: callback}) or 0
        )
        def play(_):
            for kind in events:
                callbacks[kind](None, None)
            return 0
        library.libvlc_media_player_play.side_effect = play
        ticks = itertools.count()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "movie.mkv"
            path.touch()
            with patch.object(sys, "argv", ["movie", str(path), *arguments]), \
                 patch.object(observed_movie.ctypes, "CDLL", return_value=library), \
                 patch.object(observed_movie.signal, "signal"), \
                 patch.object(observed_movie.time, "monotonic", side_effect=lambda: next(ticks) / 4), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = observed_movie.main()
        return result, library

    def test_natural_end_and_interruption(self):
        self.assertEqual(self.run_movie([0x104, 0x109, 0x106])[0], 0)
        self.assertEqual(self.run_movie([0x104, 0x106])[0], 2)
        self.assertEqual(self.run_movie([0x104, 0x10A])[0], 1)
        self.assertEqual(self.run_movie([0x104, 0x109, 0x10A])[0], 1)

    def test_pause_unknown_duration_and_short_playback_are_not_verified(self):
        self.assertEqual(self.run_movie([0x104, 0x105, 0x109])[0], 3)
        self.assertEqual(self.run_movie([0x104, 0x109], duration=-1)[0], 3)
        self.assertEqual(self.run_movie([0x104, 0x109], duration=600000)[0], 3)

    def test_seek_jump_is_not_verified(self):
        self.assertEqual(self.run_movie([0x104, 0x109], duration=1000, position=30000)[0], 3)

    def test_playlist_bounds_are_forwarded(self):
        result, library = self.run_movie([0x104, 0x109], 13000, 12000,
                                         "--start", "12", "--stop", "13", "--fullscreen")
        self.assertEqual(result, 0)
        options = [call.args[1] for call in library.libvlc_media_add_option.call_args_list]
        self.assertEqual(options, [b":start-time=12.0", b":stop-time=13.0"])


if __name__ == "__main__":
    unittest.main()
