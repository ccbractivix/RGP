#!/usr/bin/env python3
"""Prepare or start an isolated, one-date theater playback test on macOS."""

import argparse
import getpass
import json
import os
import plistlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import theater_player as player


LABEL = "com.rgp.theater-player-test"
LIVE_LABEL = "com.rgp.theater-player"
ZONE = ZoneInfo("America/New_York")


def prepare(directory: Path, live_config: Path, date: str) -> None:
    now = datetime.now(ZONE)
    target = datetime.strptime(date + " 08:55", "%Y-%m-%d %H:%M").replace(tzinfo=ZONE)
    if now >= target or target.date() != now.date():
        raise ValueError("The test must be prepared before 8:55 a.m. on the requested date")
    if datetime.now().astimezone().utcoffset() != now.utcoffset():
        raise ValueError("The Mac's time zone does not match the theater time zone")
    plist = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    config_path = directory / "test-config.json"
    if plist.exists() or config_path.exists():
        raise ValueError("A test configuration or LaunchAgent already exists; do not overwrite it")
    with live_config.open(encoding="utf-8") as source:
        config = json.load(source)
    config.update({
        "state_file": str(directory / "test-player-state.json"),
        "promo_progress_file": str(directory / "test-promo-progress.json"),
        "trailer_duration_cache_file": str(directory / "test-duration-cache.json"),
        "trailer_settings_cache_file": str(directory / "test-trailer-settings.json"),
        "actual_end_times_file": str(directory / "test-actual-end-times.json"),
        "controlled_media_folder": str(directory / "test-controlled-media"),
        "playback_overlay_state_file": str(directory / "test-overlay-state.json"),
        "playback_overlay_executable": str(directory / "playback-overlay"),
        "media_duration_executable": str(directory / "media-duration"),
        "log_file": str(directory / "test-player.log"),
        "trailer_settings_url": "https://theater-backend-qf1b.onrender.com/api/player/trailer-settings",
        "trailer_inventory_url": "https://theater-backend-qf1b.onrender.com/api/player/trailer-inventory",
        "player_sync_token": getpass.getpass("Player sync token (input hidden): "),
    })
    if not config["player_sync_token"]:
        raise ValueError("Player sync token is required")
    if not Path(config["playback_overlay_executable"]).is_file() or not Path(config["media_duration_executable"]).is_file():
        raise ValueError("Build the test overlay and duration helper before preparing the LaunchAgent")
    settings = player.fetch_player_json(config["trailer_settings_url"], config["player_sync_token"], 10)
    if not all(isinstance(settings.get(key), list) for key in ("clips", "titles", "mainFeatures")):
        raise ValueError("Backend trailer settings are invalid")
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(config, output, indent=2)
    plist.parent.mkdir(parents=True, exist_ok=True)
    agent = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "--run", date],
        "WorkingDirectory": str(directory),
        "StartCalendarInterval": {"Month": target.month, "Day": target.day, "Hour": 8, "Minute": 55},
        "ProcessType": "Interactive",
        "StandardOutPath": str(directory / "test-launchd.out.log"),
        "StandardErrorPath": str(directory / "test-launchd.err.log"),
    }
    with plist.open("xb") as output:
        plistlib.dump(agent, output)
    print(f"Prepared {plist}; test files and logs: {directory}")
    print("The agent is not loaded. Stop the live player before 8:55 a.m.")


def start(directory: Path, date: str) -> None:
    now = datetime.now(ZONE)
    if (now.date().isoformat() != date or now.hour != 8 or not 55 <= now.minute < 59
            or datetime.now().astimezone().utcoffset() != now.utcoffset()):
        raise ValueError("Test start is outside the approved 8:55–8:58 theater-local window")
    subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    live = subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/{LIVE_LABEL}"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if live.returncode == 0:
        raise ValueError("Live player is still registered; refusing to start a second player")
    vlc = subprocess.run(["/usr/bin/pgrep", "-x", "VLC"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if vlc.returncode != 1:
        raise ValueError("VLC is running or could not be checked; refusing to start")
    config_path = directory / "test-config.json"
    config = player.load_config(config_path)
    schedule = player.fetch_json(config["schedule_url"], 10)
    if schedule.get("timezone") != "America/New_York":
        raise ValueError("Backend schedule time zone is invalid")
    matches = [show for show in schedule.get("shows", [])
               if show.get("date") == date and str(show.get("startTime", ""))[:5] == "09:00"
               and show.get("libraryId") == "tt29355505" and not show.get("blockedByClosure")]
    if len(matches) != 1 or player.active_show(schedule, config, now):
        raise ValueError("The 9:00 a.m. test schedule changed or another movie is active")
    print("Starting isolated player against the real backend schedule", flush=True)
    os.execv(sys.executable, [sys.executable, "-u", str(directory / "theater_player.py"),
                              "--config", str(config_path)])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare", metavar="DATE")
    group.add_argument("--run", metavar="DATE")
    args = parser.parse_args()
    directory = Path(__file__).resolve().parent
    try:
        if args.prepare:
            prepare(directory, Path.home() / "TheaterPlayer/config.json", args.prepare)
        else:
            start(directory, args.run)
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Test not started: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
