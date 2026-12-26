#!/usr/bin/env python3
"""Read-only schedule and power-on check; never requests shutdown."""

import argparse
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from shutdown_runtime import check_shutdown, next_daily_power_on, read_power_schedule
from theater_player import fetch_json, load_config, read_state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--show-key", help="Showing key; defaults to the current player state")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        key = args.show_key or read_state(Path(config["state_file"]).expanduser()).get("key")
        if not isinstance(key, str) or not key:
            raise ValueError("No current showing key; run while the intended showing is in player state")
        power = read_power_schedule()
        schedule = fetch_json(config["schedule_url"], int(config["schedule_timeout_seconds"]))
        now = datetime.now().timestamp()
        wake = next_daily_power_on(power, now, schedule["timezone"])
        print("Next recognized daily power-on:",
              datetime.fromtimestamp(wake, ZoneInfo(schedule["timezone"])).isoformat())
        allowed, reason = check_shutdown(schedule, key, now, power)
        print("Schedule and power-on preflight:", reason)
        print("Read-only: completion, Automation permission, and actual power-off are not tested.")
        return 0 if allowed else 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"Preflight unavailable: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
