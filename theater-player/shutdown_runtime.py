"""Opt-in shutdown preflight for a supervised theater Mac test."""

import logging
import re
import subprocess
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from shutdown_policy import schedule_allows_shutdown


def next_daily_power_on(output: str, now: float, timezone: str) -> float:
    """Accept only the known daily power-on format, never wake-only events."""
    zone = ZoneInfo(timezone)
    lines = output.splitlines()
    if "Repeating power events:" not in [line.strip() for line in lines]:
        raise ValueError("No recognizable repeating power schedule")
    repeating = False
    power_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped == "Repeating power events:":
            repeating = True
            continue
        if stripped.endswith(":") and not line.startswith((" ", "\t")):
            repeating = False
        if repeating and re.match(r"^(?:wakepoweron|poweron|wakeorpoweron)\b", stripped, re.I):
            power_lines.append(stripped)
    if len(power_lines) != 1:
        raise ValueError("Expected one repeating power-on event")
    match = re.fullmatch(
        r"(?:wakepoweron|poweron|wakeorpoweron) at (\d{1,2}):(\d{2})(AM|PM) every day",
        power_lines[0], re.I,
    )
    if not match:
        raise ValueError("Repeating power-on is not a recognized daily event")
    hour, minute = int(match[1]), int(match[2])
    if not 1 <= hour <= 12 or minute > 59:
        raise ValueError("Invalid power-on time")
    hour = hour % 12 + (12 if match[3].upper() == "PM" else 0)
    local_now = datetime.fromtimestamp(now, zone)
    date = local_now.date()
    for day in (date, date + timedelta(days=1)):
        naive = datetime(day.year, day.month, day.day, hour, minute)
        candidates = set()
        for fold in (0, 1):
            aware = naive.replace(tzinfo=zone, fold=fold)
            timestamp = aware.timestamp()
            if datetime.fromtimestamp(timestamp, zone).replace(tzinfo=None) == naive:
                candidates.add(timestamp)
        if len(candidates) != 1:
            raise ValueError("Power-on time is ambiguous or nonexistent")
        candidate = candidates.pop()
        if candidate > now:
            # pmset uses the Mac's local time; do not assume the configured zone matches.
            if (datetime.fromtimestamp(now).astimezone().utcoffset() != local_now.utcoffset()
                    or datetime.fromtimestamp(candidate).astimezone().utcoffset()
                    != datetime.fromtimestamp(candidate, zone).utcoffset()):
                raise ValueError("Mac and theater time zones disagree")
            return candidate
    raise ValueError("Could not determine next power-on")


def check_shutdown(schedule: dict, showing_key: str, now: float, pmset_output: str) -> tuple[bool, str]:
    try:
        power_on = next_daily_power_on(pmset_output, now, schedule["timezone"])
    except (ValueError, KeyError, TypeError, OSError, OverflowError) as exc:
        return False, f"Power-on cannot be verified: {exc}"
    return schedule_allows_shutdown(schedule, showing_key, now, power_on)


def read_power_schedule() -> str:
    result = subprocess.run(
        ["/usr/bin/pmset", "-g", "sched"], check=True, capture_output=True,
        text=True, timeout=5,
    )
    return result.stdout


def other_vlc_running() -> bool:
    for args in (["/usr/bin/pgrep", "-x", "VLC"],
                 ["/usr/bin/pgrep", "-f", "[o]bserved_movie.py"]):
        result = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=5)
        if result.returncode == 0:
            return True
        if result.returncode != 1:
            raise OSError("Could not check for other VLC playback")
    return False


def request_power_off() -> None:
    # This can require a macOS Automation permission and may be denied or cancelled.
    subprocess.run(
        ["/usr/bin/osascript", "-e", 'tell application "System Events" to shut down'],
        check=True, timeout=15,
    )
    logging.warning("Shutdown requested; macOS may still require confirmation")
