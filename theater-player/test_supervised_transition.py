import importlib.util
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import theater_player as player


spec = importlib.util.spec_from_file_location(
    "supervised_transition", Path(__file__).with_name("supervised-transition-test.py")
)
transition = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transition)


class SnapshotTests(unittest.TestCase):
    def test_snapshot_uses_real_approval_and_schedule(self):
        timezone = ZoneInfo("America/New_York")
        now = datetime.now(timezone)

        def show(when, identifier):
            return {"date": when.strftime("%Y-%m-%d"), "startTime": when.strftime("%H:%M:%S"),
                    "runtimeMin": 120, "libraryId": identifier, "blockedByClosure": False}

        schedule = {"timezone": "America/New_York", "shows": [
            show(now + timedelta(hours=2), "tt0000001"),
            show(now + timedelta(days=1), "tt0000002"),
        ]}
        with tempfile.TemporaryDirectory() as directory:
            trailer = Path(directory) / "[tt0000002] Trailer.mp4"
            trailer.write_bytes(b"approved")
            record = {"clipId": player.clip_identity(trailer), "state": "available",
                      "disabled": False, "childApproved": True}
            settings = {"clips": [record], "titles": [
                {"id": "tt0000001", "kidFriendlyTrailersOnly": True}], "mainFeatures": []}
            config = {"schedule_url": "https://example.test", "player_sync_token": "private"}

            def response(*_args, **_kwargs):
                return io.BytesIO(json.dumps(settings).encode())

            with patch.object(player, "fetch_json", return_value=schedule), \
                 patch.object(transition, "build_opener") as opener:
                opener.return_value.open.side_effect = response
                result, _, target = transition.live_snapshot(config, trailer, now + timedelta(minutes=5))
                self.assertEqual(target["libraryId"], "tt0000001")
                self.assertTrue(target["kidFriendlyTrailersOnly"])
                self.assertIn(target, result["shows"])
                record["childApproved"] = False
                with self.assertRaisesRegex(ValueError, "not approved"):
                    transition.live_snapshot(config, trailer, now + timedelta(minutes=5))
                record["childApproved"] = True
                record["disabled"] = True
                with self.assertRaisesRegex(ValueError, "not enabled"):
                    transition.live_snapshot(config, trailer, now + timedelta(minutes=5))


if __name__ == "__main__":
    unittest.main()
