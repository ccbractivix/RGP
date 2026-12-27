import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from subprocess import CalledProcessError
from unittest.mock import patch

from activity_log import ActivityLog, player_event, system_events


class ActivityLogTests(unittest.TestCase):
    def test_player_messages_describe_requests_not_confirmed_playback(self):
        examples = (
            ("Theater player started", "Player service started"),
            ("Shutdown requested", "Player service stopping (reason not verified)"),
            ("Starting VLC at 0 seconds: /movies/[tt1234567] Film.mp4",
             "Movie launch requested: [tt1234567] Film.mp4"),
            ("Starting VLC playlist: /movies/film.m3u", "Movie playlist launch requested: film.m3u"),
            ("Starting trailer clip: /media/trailer.mp4", "Trailer clip launch requested: trailer.mp4"),
            ("Starting Trailers clip: /media/old.mp4", "Trailer clip launch requested: old.mp4"),
            ("Starting Welcome Clips clip: /media/welcome.mp4", "Welcome clip launch requested: welcome.mp4"),
        )
        for message, expected in examples:
            with self.subTest(message=message):
                line = f"2026-12-27 08:49:02,521 INFO {message}"
                self.assertEqual(player_event(line), ("2026-12-27 08:49:02", expected))
        self.assertIsNone(player_event("2026-12-27 08:49:02,521 WARNING Something failed"))

    def test_backfill_restart_partial_lines_and_truncation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "player.log"
            source.write_bytes(
                b"2026-12-26 20:00:00,000 INFO Theater player started\n"
                b"2026-12-27 08:30:20,000 INFO Theater player started\n"
                b"2026-12-27 08:49:02,000 INFO Starting trailer clip: /a/clip.mp4"
            )
            logger = ActivityLog(root / "reports", source, datetime(2026, 12, 27, 9))
            logger.read_player()
            logger.write_reports()
            report = root / "reports" / "2026-12-27.txt"
            self.assertIn("Player service started", report.read_text())
            self.assertNotIn("clip.mp4", report.read_text())
            with source.open("ab") as output:
                output.write(b"\n")
            logger.read_player()
            logger.write_reports()
            self.assertEqual(report.read_text().count("clip.mp4"), 1)
            logger.close()
            logger = ActivityLog(root / "reports", source, datetime(2026, 12, 27, 10))
            logger.read_player()
            logger.write_reports()
            self.assertEqual(report.read_text().count("clip.mp4"), 1)
            source.write_text("2026-12-27 10:00:00,000 INFO Shutdown requested\n")
            logger.read_player()
            logger.write_reports()
            self.assertIn("10:00:00  Player service stopping", report.read_text())
            logger.close()

    def test_mac_records_and_year_rollover(self):
        now = datetime(2027, 1, 1, 8, 31)
        lines = ("reboot time                                Fri Jan  1 08:30\n"
                 "shutdown time                              Thu Dec 31 23:59\n")
        events = system_events(lines, now, "2026-12-31")
        self.assertEqual(events[0][1], "2027-01-01 08:30:00")
        self.assertEqual(events[1][1], "2026-12-31 23:59:00")

    def test_exact_boot_and_shutdown_from_mac_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            logger = ActivityLog(root / "reports", root / "player.log", datetime(2026, 12, 27, 9))
            boot = type("Result", (), {"stdout": "{ sec = 1798378205, usec = 891044 }"})()
            last = type("Result", (), {"stdout": "shutdown time  Sun Dec 27 02:10\n"})()
            with patch("activity_log.subprocess.run", side_effect=[boot, last]):
                logger.read_system(datetime(2026, 12, 27, 9))
            rows = list(logger.db.execute("SELECT description FROM events"))
            self.assertEqual(len(rows), 2)
            self.assertTrue(any("Mac shutdown" in row[0] for row in rows))
            logger.close()

    def test_boot_is_retained_when_shutdown_history_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            logger = ActivityLog(root / "reports", root / "player.log", datetime(2026, 12, 27, 9))
            boot = type("Result", (), {"stdout": "{ sec = 1798378205, usec = 891044 }"})()
            with patch("activity_log.subprocess.run", side_effect=[boot, CalledProcessError(1, "last")]):
                with self.assertRaises(CalledProcessError):
                    logger.read_system(datetime(2026, 12, 27, 9))
            self.assertEqual(logger.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
            logger.close()


if __name__ == "__main__":
    unittest.main()
