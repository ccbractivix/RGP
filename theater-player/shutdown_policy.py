"""Fail-safe shutdown eligibility; does not execute a power command."""

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class ShutdownInputs:
    completion_verified: bool
    playback_active: bool
    schedule_fresh: bool
    showing_is_last_for_day: bool
    pending_show_before_wake: bool
    wake_verified: bool
    seconds_since_completion: float


def shutdown_decision(state: ShutdownInputs) -> tuple[bool, str]:
    flags = (state.completion_verified, state.playback_active, state.schedule_fresh,
             state.showing_is_last_for_day, state.pending_show_before_wake, state.wake_verified)
    if not all(type(flag) is bool for flag in flags):
        return False, "Shutdown inputs are invalid"
    if not state.completion_verified:
        return False, "Movie completion is not verified"
    if state.playback_active:
        return False, "Playback is active"
    if not state.schedule_fresh:
        return False, "Schedule is unavailable or stale"
    if not state.showing_is_last_for_day:
        return False, "A later showing is scheduled for this day"
    if not state.wake_verified:
        return False, "Next power-on has not been verified"
    if state.pending_show_before_wake:
        return False, "A showing is scheduled before the next power-on"
    if (type(state.seconds_since_completion) not in (int, float)
            or not math.isfinite(state.seconds_since_completion) or state.seconds_since_completion < 300):
        return False, "Five-minute wait has not elapsed"
    return True, "Shutdown eligible"


def schedule_allows_shutdown(schedule: dict, showing_key: str, now: float,
                             next_power_on: float) -> tuple[bool, str]:
    """Conservatively check the playback feed against a confirmed power-on."""
    if not math.isfinite(now) or not math.isfinite(next_power_on) or next_power_on <= now:
        return False, "Next power-on is missing or not in the future"
    try:
        zone = ZoneInfo(schedule["timezone"])
        shows = schedule["shows"]
        future_days = schedule["futureDays"]
        if not isinstance(shows, list) or type(future_days) is not int or future_days < 1:
            raise ValueError("Invalid playback feed")
        local_today = datetime.fromtimestamp(now, zone).date()
        covered_until = datetime.fromtimestamp(next_power_on + 1800, zone).date()
        if covered_until > local_today + timedelta(days=future_days):
            return False, "Next power-on is outside the schedule window"
        entries = []
        for show in shows:
            if not isinstance(show, dict) or type(show.get("blockedByClosure")) is not bool:
                raise ValueError("Invalid showing")
            date, start, library = show["date"], show["startTime"], show["libraryId"]
            if (not all(isinstance(value, str) and value for value in (date, start, library))
                    or not re.fullmatch(r"tt\d{7,8}(?::v\d+)?", library, re.IGNORECASE)):
                raise ValueError("Invalid showing identity")
            start_text = start if len(start) == 8 else f"{start}:00" if len(start) == 5 else ""
            naive = datetime.strptime(f"{date} {start_text}", "%Y-%m-%d %H:%M:%S")
            if naive.strftime("%Y-%m-%d %H:%M:%S") != f"{date} {start_text}":
                raise ValueError("Noncanonical showing time")
            candidates = set()
            for fold in (0, 1):
                local = naive.replace(tzinfo=zone, fold=fold)
                utc = local.astimezone(timezone.utc)
                if utc.astimezone(zone).replace(tzinfo=None) == naive:
                    candidates.add(utc.timestamp())
            if len(candidates) != 1:
                raise ValueError("Ambiguous or nonexistent showing time")
            key = f"|{date}|{start}|{library}"
            entries.append((key, date, candidates.pop(), show["blockedByClosure"]))
        matches = [entry for entry in entries if entry[0] == showing_key and not entry[3]]
        if len(matches) != 1:
            return False, "Finished showing is missing, duplicated, or closed"
        _, target_date, target_start, _ = matches[0]
        if target_start > now:
            return False, "Finished showing is scheduled in the future"
        for key, date, start, blocked in entries:
            if key == showing_key or blocked:
                continue
            if date == target_date and start >= target_start:
                return False, "A later or overlapping showing is scheduled that day"
            if target_start <= start < next_power_on + 1800:
                return False, "Another showing may be affected before the next power-on"
        return True, "Schedule permits shutdown"
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return False, "Playback schedule cannot be verified"
