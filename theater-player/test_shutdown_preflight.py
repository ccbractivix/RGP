import contextlib
import io
import sys
import unittest
from unittest.mock import patch

import shutdown_preflight


class ShutdownPreflightTests(unittest.TestCase):
    def test_preflight_is_read_only_and_reports_result(self):
        config = {"state_file": "state.json", "schedule_url": "test", "schedule_timeout_seconds": 5}
        schedule = {"timezone": "America/New_York", "shows": []}
        output = io.StringIO()
        with patch.object(sys, "argv", ["preflight", "--config", "config.json"]), \
             patch.object(shutdown_preflight, "load_config", return_value=config), \
             patch.object(shutdown_preflight, "read_state", return_value={"key": "key"}), \
             patch.object(shutdown_preflight, "fetch_json", return_value=schedule), \
             patch.object(shutdown_preflight, "read_power_schedule", return_value="power"), \
             patch.object(shutdown_preflight, "next_daily_power_on", return_value=1798378200), \
             patch.object(shutdown_preflight, "check_shutdown", return_value=(False, "Later show")), \
             contextlib.redirect_stdout(output):
            self.assertEqual(shutdown_preflight.main(), 1)
        self.assertIn("Later show", output.getvalue())
        self.assertIn("Read-only", output.getvalue())


if __name__ == "__main__":
    unittest.main()
