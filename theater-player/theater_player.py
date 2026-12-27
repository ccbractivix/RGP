#!/usr/bin/env python3
"""Scheduled local VLC playback for the theater."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import math
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, Optional
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
from zoneinfo import ZoneInfo


IMDB_RE = re.compile(r"tt\d{7,8}", re.IGNORECASE)
PLAYLIST_EXTENSIONS = {".m3u", ".m3u8"}
PROMOTION_TIME_WINDOW_MINUTES = 90
SHOW_RUN_GAP_DAYS = 7
PROMO_CLIP_GRACE_SECONDS = 120
POST_SHOW_PROMO_SECONDS = 15 * 60


def load_config(path: Path) -> Dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        config = json.load(f)
    config.setdefault("poll_seconds", 10)
    config.setdefault("schedule_timeout_seconds", 5)
    config.setdefault("schedule_max_age_seconds", 21600)
    config.setdefault("fullscreen", True)
    config.setdefault("recursive_search", True)
    config.setdefault("media_extensions", [".mp4", ".m4v", ".mov", ".mkv"])
    config.setdefault("promo_extensions", [".mp4", ".m4v", ".mov"])
    config.setdefault("state_file", str(path.resolve().parent / "player-state.json"))
    config.setdefault("promo_progress_file", str(path.resolve().parent / "promo-progress.json"))
    config.setdefault("trailers_folder", str(Path(config["movie_folder"]).expanduser() / "Trailers"))
    config.setdefault("welcome_clips_folder", str(Path(config["movie_folder"]).expanduser() / "Welcome Clips"))
    config.setdefault("overlay_display_name", "")
    config.setdefault("playback_overlay_executable", str(path.resolve().parent / "playback-overlay"))
    config.setdefault("media_duration_executable", str(path.resolve().parent / "media-duration"))
    config.setdefault("playback_overlay_state_file", str(path.resolve().parent / "playback-overlay-state.json"))
    config.setdefault("trailer_duration_cache_file", str(path.resolve().parent / "trailer-duration-cache.json"))
    if not 1 <= int(config["poll_seconds"]) <= 30:
        raise ValueError("poll_seconds must be between 1 and 30")
    if not 1 <= int(config["schedule_timeout_seconds"]) <= 30:
        raise ValueError("schedule_timeout_seconds must be between 1 and 30")
    if int(config["schedule_max_age_seconds"]) < 1:
        raise ValueError("schedule_max_age_seconds must be positive")
    return config


def setup_logging(config: Dict[str, Any]) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if config.get("log_file"):
        path = Path(config["log_file"]).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def fetch_json(url: str, timeout: int = 5) -> Dict[str, Any]:
    with urlopen(url, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("shows"), list):
        raise ValueError("Invalid playback schedule: expected an object with a shows array")
    if not all(isinstance(show, dict) for show in data["shows"]):
        raise ValueError("Invalid playback schedule: shows must be objects")
    ZoneInfo(data.get("timezone") or "America/New_York")
    return data


def now_in_timezone(timezone_name: str) -> datetime:
    return datetime.now(ZoneInfo(timezone_name))


def timestamp_in_timezone(timestamp: float, timezone_name: str) -> datetime:
    return datetime.fromtimestamp(timestamp, ZoneInfo(timezone_name))


def parse_show_time(show: Dict[str, Any], key: str, timezone_name: str) -> Optional[datetime]:
    value = show.get(key)
    if not show.get("date") or not value:
        return None
    try:
        dt = datetime.strptime(f"{show['date']} {str(value)[:8]}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.replace(tzinfo=ZoneInfo(timezone_name))


def show_window(show: Dict[str, Any], timezone_name: str) -> Optional[tuple[datetime, datetime]]:
    start = parse_show_time(show, "startTime", timezone_name)
    if not start:
        return None
    # Runtime is elapsed time, not a wall-clock difference across a DST change.
    try:
        runtime = int(show.get("runtimeMin") or 0)
    except (ValueError, TypeError):
        runtime = 0
    if runtime > 0:
        end = datetime.fromtimestamp(start.timestamp() + runtime * 60, start.tzinfo)
    else:
        end = parse_show_time(show, "endTime", timezone_name)
        if not end:
            return None
        if end <= start:
            end += timedelta(days=1)
    return start, end


def eligible(show: Dict[str, Any]) -> bool:
    return not show.get("blockedByClosure") and bool(IMDB_RE.fullmatch(str(show.get("libraryId", ""))))


def show_key(show: Dict[str, Any]) -> str:
    return f"|{show.get('date')}|{show.get('startTime')}|{show.get('libraryId')}"


def active_show(schedule: Dict[str, Any], config: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    current = now or now_in_timezone(timezone_name)
    active = []
    for show in schedule["shows"]:
        window = show_window(show, timezone_name) if eligible(show) else None
        if window and window[0].timestamp() <= current.timestamp() < window[1].timestamp():
            active.append((window[0].timestamp(), show))
    if not active:
        return None
    active.sort(key=lambda item: item[0], reverse=True)
    return active[0][1]


def candidate_files(movie_folder: Path, recursive: bool, extensions: Iterable[str]) -> Iterable[Path]:
    wanted = {ext.lower() for ext in extensions}
    iterator = movie_folder.rglob("*") if recursive else movie_folder.iterdir()
    for path in iterator:
        if path.is_file() and path.suffix.lower() in wanted:
            yield path


def library_files(
    movie_folder: Path,
    recursive: bool,
    extensions: Iterable[str],
    config: Dict[str, Any],
) -> Iterable[Path]:
    excluded = (
        Path(config.get("trailers_folder", movie_folder / "Trailers")).expanduser().resolve(),
        Path(config.get("welcome_clips_folder", movie_folder / "Welcome Clips")).expanduser().resolve(),
    )
    for path in candidate_files(movie_folder, recursive, extensions):
        resolved = path.resolve()
        if not any(resolved.is_relative_to(folder) for folder in excluded):
            yield path


def find_movie_file(movie_folder: Path, imdb_id: str, config: Dict[str, Any]) -> Optional[Path]:
    matches = []
    movie_extensions = {ext.lower() for ext in config["media_extensions"]} - PLAYLIST_EXTENSIONS
    for path in library_files(movie_folder, bool(config["recursive_search"]), movie_extensions, config):
        match = IMDB_RE.search(path.name)
        if match and match.group(0).lower() == imdb_id.lower():
            matches.append(path)
    if len(matches) > 1:
        raise ValueError(f"Multiple files match {imdb_id}: {', '.join(map(str, matches))}")
    if matches:
        with matches[0].open("rb") as f:
            if not f.read(1):
                raise ValueError(f"Movie file is empty: {matches[0]}")
        return matches[0]
    return None


@dataclass(frozen=True)
class PlaybackSource:
    media: Path
    playlist: Optional[Path] = None
    start: float = 0
    stop: Optional[float] = None


def parse_playlist(path: Path, extensions: Iterable[str]) -> PlaybackSource:
    options: Dict[str, float] = {}
    media = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTVLCOPT:"):
            if media:
                raise ValueError(f"Playlist options must appear before the movie path: {path}")
            option, separator, value = line[len("#EXTVLCOPT:"):].partition("=")
            if not separator or option not in ("start-time", "stop-time") or option in options:
                raise ValueError(f"Unsupported or duplicate playlist option in {path}: {line}")
            try:
                number = float(value)
            except ValueError:
                raise ValueError(f"Invalid playlist time in {path}: {line}") from None
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"Invalid playlist time in {path}: {line}")
            options[option] = number
        elif line == "#EXTM3U" or line.startswith("#EXTINF:"):
            continue
        elif line.startswith("#"):
            raise ValueError(f"Unsupported playlist instruction in {path}: {line}")
        else:
            if "://" in line:
                url = urlsplit(line)
                if (url.scheme != "file" or url.netloc.lower() not in ("", "localhost")
                        or not url.path.startswith("/") or "?" in line or "#" in line
                        or re.search(r"%(?![0-9a-fA-F]{2})", url.path)):
                    raise ValueError(f"Playlist media must be a local file path or file URL: {line}")
                try:
                    local_path = unquote(url.path, errors="strict")
                except UnicodeDecodeError:
                    raise ValueError(f"Invalid encoding in playlist file URL: {line}") from None
                if "\0" in local_path:
                    raise ValueError(f"Invalid playlist file URL: {line}")
                target = Path(local_path)
            else:
                target = Path(line).expanduser()
            if not target.is_absolute():
                target = path.parent / target
            media.append(target)
    if len(media) != 1:
        raise ValueError(f"Playlist must reference exactly one local movie: {path}")
    target = media[0]
    if target.suffix.lower() not in ({ext.lower() for ext in extensions} - PLAYLIST_EXTENSIONS):
        raise ValueError(f"Unsupported playlist movie type: {target}")
    if not target.is_file():
        raise ValueError(f"Playlist movie not found: {target}")
    with target.open("rb") as f:
        if not f.read(1):
            raise ValueError(f"Playlist movie is empty: {target}")
    start = options.get("start-time", 0)
    stop = options.get("stop-time")
    if stop is not None and stop <= start:
        raise ValueError(f"Playlist stop-time must be greater than start-time: {path}")
    return PlaybackSource(media=target, playlist=path, start=start, stop=stop)


def find_playback_source(movie_folder: Path, imdb_id: str, config: Dict[str, Any]) -> Optional[PlaybackSource]:
    playlists = []
    for path in library_files(movie_folder, bool(config["recursive_search"]), PLAYLIST_EXTENSIONS, config):
        match = IMDB_RE.search(path.name)
        if match and match.group(0).lower() == imdb_id.lower():
            playlists.append(path)
    if len(playlists) > 1:
        raise ValueError(f"Multiple playlists match {imdb_id}: {', '.join(map(str, playlists))}")
    if playlists:
        return parse_playlist(playlists[0], config["media_extensions"])
    movie = find_movie_file(movie_folder, imdb_id, config)
    return PlaybackSource(media=movie) if movie else None


@dataclass(frozen=True)
class PromoClip:
    path: Path
    duration: float
    kind: str
    title: Optional[str] = None
    next_show: Optional[Dict[str, Any]] = None


class DurationCache:
    def __init__(self, path: Path, executable: Path) -> None:
        self.path = path
        self.executable = executable
        self.entries: Dict[str, Any] = {}
        if path.exists():
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    self.entries = cached
                else:
                    logging.warning("Ignoring invalid trailer duration cache: %s", path)
            except (OSError, json.JSONDecodeError):
                logging.warning("Could not read trailer duration cache: %s", path, exc_info=True)

    def duration(self, media: Path) -> float:
        stat = media.stat()
        key = str(media.resolve())
        cached = self.entries.get(key)
        if (isinstance(cached, dict) and cached.get("size") == stat.st_size
                and cached.get("mtime_ns") == stat.st_mtime_ns):
            duration = cached.get("duration")
            if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0:
                return float(duration)

        if not self.executable.is_file() or not os.access(self.executable, os.X_OK):
            raise RuntimeError(f"Media duration tool is unavailable: {self.executable}")
        result = subprocess.run(
            [str(self.executable), str(media)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            raise ValueError(f"Could not inspect media duration for {media}: {detail}")
        try:
            duration = float(result.stdout.strip())
        except ValueError:
            raise ValueError(f"Media duration tool returned invalid output for {media}") from None
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"Media duration is invalid for {media}")
        self.entries[key] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "duration": duration}
        self._save()
        return duration

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(self.entries, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.path)


class PlaybackOverlay:
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.process: Optional[subprocess.Popen] = None
        self.warned = False
        self.state_path = Path(config["playback_overlay_state_file"]).expanduser()

    def update(self, up_next: Optional[Dict[str, Any]] = None, promo: Optional[Dict[str, str]] = None) -> None:
        display_name = str(self.config.get("overlay_display_name") or "").strip()
        if not display_name:
            if not self.warned:
                logging.warning("Playback overlays disabled: overlay_display_name is not configured")
                self.warned = True
            return
        executable = Path(self.config["playback_overlay_executable"]).expanduser()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            if not self.warned:
                logging.error("Playback overlay executable is unavailable: %s", executable)
                self.warned = True
            return

        write_state(self.state_path, {
            "upNext": up_next,
            "promo": promo,
            "updatedAt": time.time(),
        })
        if self.process and self.process.poll() is None:
            return
        if self.process:
            logging.error("Playback overlay exited with status %s; restarting", self.process.returncode)
        log_path = self.state_path.with_name("logs").joinpath("playback-overlay.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [str(executable), "--state-file", str(self.state_path), display_name],
                stdout=log, stderr=log,
            )

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None
        if self.state_path.exists():
            write_state(self.state_path, {"upNext": None, "promo": None, "updatedAt": time.time()})


class PromoProgress:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.gap_key: Optional[str] = None
        self.played: set[str] = set()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.gap_key = data.get("gapKey") if isinstance(data.get("gapKey"), str) else None
                    clips = data.get("played")
                    if isinstance(clips, list) and all(isinstance(item, str) for item in clips):
                        self.played = set(clips)
            except (OSError, json.JSONDecodeError):
                logging.warning("Could not read trailer progress file: %s", path, exc_info=True)

    def begin_gap(self, gap_key: str) -> None:
        if self.gap_key == gap_key:
            return
        self.gap_key = gap_key
        self.played.clear()
        self._save()

    def mark_started(self, path: Path) -> None:
        self.played.add(str(path.resolve()))
        self._save()

    def has_played(self, path: Path) -> bool:
        return str(path.resolve()) in self.played

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as output:
            json.dump({"gapKey": self.gap_key, "played": sorted(self.played)}, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.path)


def first_showings_by_run(schedule: Dict[str, Any]) -> list[Dict[str, Any]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    shows = []
    for show in schedule.get("shows", []):
        if not eligible(show):
            continue
        window = show_window(show, timezone_name)
        if window:
            shows.append((window[0], show))
    shows.sort(key=lambda pair: pair[0].timestamp())
    last_by_movie: Dict[str, datetime] = {}
    firsts = []
    for start, show in shows:
        library_id = str(show["libraryId"]).lower()
        previous = last_by_movie.get(library_id)
        if previous is None or (start.date() - previous.date()).days >= SHOW_RUN_GAP_DAYS:
            firsts.append(show)
        last_by_movie[library_id] = start
    return firsts


def promotion_targets(
    schedule: Dict[str, Any],
    target_show: Dict[str, Any],
    now: datetime,
) -> list[Dict[str, Any]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    target_start = parse_show_time(target_show, "startTime", timezone_name)
    if not target_start:
        return []
    target_minute = target_start.hour * 60 + target_start.minute
    target_id = str(target_show.get("libraryId", "")).lower()
    targets = []
    for show in first_showings_by_run(schedule):
        start = parse_show_time(show, "startTime", timezone_name)
        if not start or start.timestamp() <= now.timestamp():
            continue
        if str(show.get("libraryId", "")).lower() == target_id:
            continue
        show_date = start.date()
        horizon = 5 if show.get("isHoliday") else 3
        day_delta = (show_date - now.date()).days
        if day_delta < 0 or day_delta > horizon:
            continue
        minute = start.hour * 60 + start.minute
        if abs(minute - target_minute) > PROMOTION_TIME_WINDOW_MINUTES:
            continue
        targets.append(show)
    targets.sort(key=lambda show: (
        show.get("date", ""), str(show.get("startTime", "")), str(show.get("libraryId", ""))
    ))
    return targets


def _pack_clips(clips: list[PromoClip], available_seconds: int) -> list[PromoClip]:
    states: Dict[int, tuple[int, ...]] = {0: ()}
    for index, clip in enumerate(clips):
        seconds = max(1, math.ceil(clip.duration))
        additions: Dict[int, tuple[int, ...]] = {}
        for total, selected in states.items():
            combined = total + seconds
            if combined > available_seconds:
                continue
            choice = selected + (index,)
            existing = states.get(combined) or additions.get(combined)
            if existing is None or choice < existing:
                additions[combined] = choice
        for total, selected in additions.items():
            existing = states.get(total)
            if existing is None or selected < existing:
                states[total] = selected
    best = states[max(states)]
    return [clips[index] for index in best]


def build_lineup(
    schedule: Dict[str, Any],
    target_show: Dict[str, Any],
    now: datetime,
    trailers_folder: Path,
    welcome_folder: Path,
    extensions: Iterable[str],
    available_seconds: int,
    duration_for: Any,
    already_played: Optional[set[str]] = None,
) -> list[PromoClip]:
    if available_seconds <= 0:
        return []
    trailer_extensions = {ext.lower() for ext in extensions} - PLAYLIST_EXTENSIONS
    trailer_clips: list[PromoClip] = []
    trailer_files = list(candidate_files(trailers_folder, True, trailer_extensions))
    for show in promotion_targets(schedule, target_show, now):
        imdb_id = str(show.get("libraryId", "")).lower()
        for path in trailer_files:
            if already_played and str(path.resolve()) in already_played:
                continue
            match = IMDB_RE.search(path.name)
            if not match or match.group(0).lower() != imdb_id:
                continue
            try:
                duration = duration_for(path)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                logging.exception("Skipping trailer with unreadable duration: %s", path)
                continue
            trailer_clips.append(PromoClip(
                path=path, duration=duration, kind="trailer",
                title=str(show.get("title") or imdb_id), next_show=show,
            ))
    trailer_clips.sort(key=lambda clip: (
        clip.next_show.get("date", ""), str(clip.next_show.get("startTime", "")), str(clip.path)
    ))
    selected_trailers = _pack_clips(trailer_clips, available_seconds)
    remaining = available_seconds - sum(math.ceil(clip.duration) for clip in selected_trailers)

    welcome_clips: list[PromoClip] = []
    if welcome_folder.is_dir():
        for path in sorted(candidate_files(welcome_folder, True, trailer_extensions)):
            if already_played and str(path.resolve()) in already_played:
                continue
            try:
                duration = duration_for(path)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                logging.exception("Skipping welcome clip with unreadable duration: %s", path)
                continue
            welcome_clips.append(PromoClip(path=path, duration=duration, kind="welcome"))
    selected_welcome = _pack_clips(welcome_clips, remaining)
    return selected_trailers + selected_welcome


def countdown_label(next_start: Optional[datetime], now: datetime) -> Optional[str]:
    if not next_start:
        return None
    remaining = int(next_start.timestamp() - now.timestamp())
    if remaining < 0:
        return "Starting soon"
    minutes, seconds = divmod(remaining, 60)
    return f"Next movie starts in {minutes:02d}:{seconds:02d}"


def format_next_show(show: Dict[str, Any], timezone_name: str) -> Optional[str]:
    start = parse_show_time(show, "startTime", timezone_name)
    if not start:
        return None
    hour = start.strftime("%I").lstrip("0") or "12"
    return f"Next Showing: {start.strftime('%A')} {hour}:{start.strftime('%M %p')}"


def schedule_entries(schedule: Dict[str, Any]) -> list[tuple[datetime, datetime, Dict[str, Any]]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    entries = []
    for show in schedule.get("shows", []):
        if not eligible(show):
            continue
        window = show_window(show, timezone_name)
        if window:
            entries.append((window[0], window[1], show))
    return sorted(entries, key=lambda entry: entry[0].timestamp())


def next_scheduled_show(schedule: Dict[str, Any], now: datetime) -> Optional[Dict[str, Any]]:
    for start, _end, show in schedule_entries(schedule):
        if start.timestamp() > now.timestamp():
            return show
    return None


def countdown_target(
    schedule: Dict[str, Any],
    state: Dict[str, Any],
    active: Optional[Dict[str, Any]],
    now: datetime,
) -> Optional[Dict[str, Any]]:
    active_is_completed = (
        active is not None
        and state.get("status") == "completed"
        and show_key(active) == state.get("key")
    )
    return active if active and not active_is_completed else next_scheduled_show(schedule, now)


def up_next_state(
    schedule: Dict[str, Any],
    state: Dict[str, Any],
    now: datetime,
    active: Optional[Dict[str, Any]] = None,
    playing_clip: bool = False,
) -> Optional[Dict[str, Any]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    show = countdown_target(schedule, state, active if playing_clip else None, now)
    if not show:
        return None
    start = parse_show_time(show, "startTime", timezone_name)
    if not start:
        return None
    if start.timestamp() > now.timestamp():
        earlier_today = any(
            candidate.get("date") == show.get("date")
            and earlier.timestamp() < start.timestamp()
            for earlier, _end, candidate in schedule_entries(schedule)
        )
        if start.date() != now.date() or not earlier_today:
            if start.timestamp() - now.timestamp() > 15 * 60:
                return None
    elif not playing_clip:
        return None
    hour = start.strftime("%I").lstrip("0") or "12"
    return {
        "title": str(show.get("title") or ""),
        "showtime": f"{hour}:{start.strftime('%M %p')}",
        "startsAt": start.timestamp(),
        "libraryId": str(show.get("libraryId") or ""),
        "posterUrl": str(show.get("posterUrl") or ""),
    }


def promotional_context(
    schedule: Dict[str, Any],
    state: Dict[str, Any],
    now: datetime,
) -> tuple[Optional[Dict[str, Any]], Optional[datetime], int, bool]:
    """Return target show, countdown time, available clip seconds, and post-show flag."""
    timezone_name = schedule.get("timezone") or "America/New_York"
    entries = schedule_entries(schedule)
    upcoming = next(((start, show) for start, _end, show in entries
                     if start.timestamp() > now.timestamp()), None)

    completed_show = next((show for _start, _end, show in entries
                           if show_key(show) == state.get("key")
                           and state.get("status") == "completed"), None)
    completed_at = state.get("completedAt")
    if completed_show and isinstance(completed_at, (int, float)):
        elapsed = now.timestamp() - completed_at
        same_day_future = next((
            (start, show) for start, _end, show in entries
            if show.get("date") == completed_show.get("date")
            and start.timestamp() > now.timestamp()
        ), None)
        if same_day_future:
            start, show = same_day_future
            budget = int(start.timestamp() - now.timestamp())
            if budget > 0:
                return show, start, budget, False
        has_later_same_day_show = any(
            show.get("date") == completed_show.get("date")
            and start.timestamp() > (parse_show_time(completed_show, "startTime", timezone_name) or now).timestamp()
            for start, _end, show in entries
        )
        if not has_later_same_day_show and 0 <= elapsed < POST_SHOW_PROMO_SECONDS:
            completed_start = parse_show_time(completed_show, "startTime", timezone_name)
            remaining = POST_SHOW_PROMO_SECONDS - int(elapsed)
            if completed_start and remaining > 0:
                return completed_show, None, remaining, True

    if upcoming:
        start, show = upcoming
        delta = int(start.timestamp() - now.timestamp())
        same_day_previous = [
            (prev_start, prev_end, prev_show)
            for prev_start, prev_end, prev_show in entries
            if prev_show.get("date") == show.get("date")
            and prev_start.timestamp() < start.timestamp()
        ]
        if same_day_previous:
            _prev_start, prev_end, _prev_show = same_day_previous[-1]
            if prev_end.timestamp() <= now.timestamp() and delta > 0:
                return show, start, delta, False
        elif 0 < delta <= 15 * 60:
            return show, start, min(delta, 15 * 60), False
    return None, upcoming[0] if upcoming else None, 0, False


def promotion_label_for_clip(clip: PromoClip, timezone_name: str) -> Optional[Dict[str, str]]:
    if clip.kind != "trailer" or not clip.next_show:
        return None
    showing = format_next_show(clip.next_show, timezone_name)
    if not showing:
        return None
    return {
        "title": clip.title or "",
        "showing": showing,
        "libraryId": str(clip.next_show.get("libraryId") or "").lower(),
        "posterUrl": str(clip.next_show.get("posterUrl") or ""),
    }


class VlcController:
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.process: Optional[subprocess.Popen] = None

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None

    def play(self, source: PlaybackSource, offset: int = 0) -> None:
        if source.playlist and offset:
            raise ValueError("M3U late start or recovery requires operator review")
        self.stop()
        args = [str(Path(self.config["vlc_executable"]).expanduser())]
        if self.config["fullscreen"]:
            args.append("--fullscreen")
        args.extend(["--play-and-exit", "--no-video-title-show", "--audio-language=en"])
        if source.playlist:
            args.append(str(source.playlist))
            logging.info("Starting VLC playlist: %s", source.playlist)
        else:
            if offset:
                args.append(f"--start-time={offset}")
            args.append(str(source.media))
            logging.info("Starting VLC at %s seconds: %s", offset, source.media)
        self.process = subprocess.Popen(args)

    def play_clip(self, path: Path) -> None:
        self.stop()
        args = [str(Path(self.config["vlc_executable"]).expanduser())]
        if self.config["fullscreen"]:
            args.append("--fullscreen")
        args.extend(["--play-and-exit", "--no-video-title-show", "--audio-language=en", str(path)])
        logging.info("Starting %s clip: %s", path.parent.name, path)
        self.process = subprocess.Popen(args)


def read_state(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        state = json.load(f)
    if not isinstance(state, dict):
        raise ValueError("Player state must be an object")
    key = state.get("key")
    if isinstance(key, str) and key.count("|") == 3:
        state["key"] = "|" + key.split("|", 1)[1]
    return state


def write_state(path: Path, state: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def check_config(config: Dict[str, Any]) -> None:
    folder = Path(config["movie_folder"]).expanduser()
    vlc = Path(config["vlc_executable"]).expanduser()
    if not folder.is_dir():
        raise ValueError(f"Movie folder is not available: {folder}")
    if not vlc.is_file() or not os.access(vlc, os.X_OK):
        raise ValueError(f"VLC executable is not available: {vlc}")


def check_readiness(config: Dict[str, Any]) -> int:
    check_config(config)
    schedule = fetch_json(config["schedule_url"], int(config["schedule_timeout_seconds"]))
    now = now_in_timezone(schedule.get("timezone") or "America/New_York")
    failures = 0
    checked = 0
    for show in schedule["shows"]:
        if not eligible(show):
            continue
        window = show_window(show, schedule.get("timezone") or "America/New_York")
        if not window:
            print(f"ERROR: Invalid show time or runtime: {show.get('title')}")
            failures += 1
            continue
        if window[1].timestamp() <= now.timestamp():
            continue
        checked += 1
        try:
            source = find_playback_source(Path(config["movie_folder"]).expanduser(), str(show["libraryId"]), config)
            if not source:
                raise ValueError(f"No file for {show['libraryId']}")
            selection = str(source.media)
            if source.playlist:
                selection = f"{source.playlist} -> {source.media} (start={source.start}, stop={source.stop})"
            print(f"OK: {show.get('date')} {show.get('startTime')} {show.get('title')}: {selection}")
        except (OSError, ValueError) as exc:
            print(f"ERROR: {show.get('title')}: {exc}")
            failures += 1
    print(f"Checked {checked} scheduled movies.")
    movie_folder = Path(config["movie_folder"]).expanduser()
    duration_cache = DurationCache(
        Path(config.get("trailer_duration_cache_file", movie_folder / "trailer-duration-cache.json")).expanduser(),
        Path(config.get("media_duration_executable", Path(__file__).resolve().parent / "media-duration")).expanduser(),
    )
    promo_assets = 0
    for label, key, default_folder in (
        ("Trailer", "trailers_folder", movie_folder / "Trailers"),
        ("Welcome clip", "welcome_clips_folder", movie_folder / "Welcome Clips"),
    ):
        folder = Path(config.get(key, default_folder)).expanduser()
        if not folder.is_dir():
            print(f"WARNING: {label} folder is not available: {folder}")
            continue
        assets = list(candidate_files(
            folder, True, {ext.lower() for ext in config.get("promo_extensions", [".mp4", ".m4v", ".mov"])}
        ))
        for path in assets:
            promo_assets += 1
            try:
                duration = duration_cache.duration(path)
                print(f"OK: {label} ({duration:.1f} seconds): {path}")
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"ERROR: {label}: {exc}")
                failures += 1
    if promo_assets == 0:
        print("WARNING: No trailer or welcome clips were found.")
    if config.get("overlay_display_name"):
        overlay_executable = Path(config.get(
            "playback_overlay_executable", Path(__file__).resolve().parent / "playback-overlay"
        )).expanduser()
        if not overlay_executable.is_file() or not os.access(overlay_executable, os.X_OK):
            print(f"ERROR: Playback overlay executable is unavailable: {overlay_executable}")
            failures += 1
    else:
        print("WARNING: Set overlay_display_name to enable the countdown and trailer overlays.")
    print("This check does not verify codecs, complete file integrity, display, or audio output.")
    print(f"Readiness errors: {failures}.")
    return 1 if failures else 0


def run(config_path: Path) -> int:
    config = load_config(config_path)
    setup_logging(config)
    state_path = Path(config["state_file"]).expanduser()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_name(state_path.name + ".lock").open("a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another theater player is already running with this state file")
        return run_locked(config, state_path)


def run_locked(config: Dict[str, Any], state_path: Path) -> int:
    check_config(config)
    state = read_state(state_path)
    player = VlcController(config)
    overlay = PlaybackOverlay(config)
    duration_cache = DurationCache(
        Path(config["trailer_duration_cache_file"]).expanduser(),
        Path(config["media_duration_executable"]).expanduser(),
    )
    progress_path = Path(config.get("promo_progress_file") or state_path.with_name("promo-progress.json")).expanduser()
    promo_progress = PromoProgress(progress_path)
    orphan_pid = state.get("pid") if state.get("status") == "playing" else None
    if not isinstance(orphan_pid, int) or orphan_pid <= 1 or not process_exists(orphan_pid):
        orphan_pid = None
    else:
        logging.error("Previous VLC process %s still exists; waiting to avoid duplicate playback", orphan_pid)
    current_key = None
    current_kind = None
    current_clip: Optional[PromoClip] = None
    retry_key = None
    overlap_warned = None
    current_started = 0.0
    current_offset = 0
    retries = 0
    schedule: Optional[Dict[str, Any]] = None
    last_success = 0.0

    def shutdown(_signum: int, _frame: Any) -> None:
        logging.info("Shutdown requested")
        try:
            if current_key and player.process and player.process.poll() is None:
                if current_kind == "movie":
                    write_state(state_path, {
                        "key": current_key, "status": "playing",
                        "offset": current_offset + max(0, int(time.monotonic() - current_started)),
                        "pid": player.process.pid,
                    })
        except OSError:
            logging.exception("Could not save playback position during shutdown")
        finally:
            player.stop()
            overlay.stop()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    logging.info("Theater player started")
    while True:
        try:
            try:
                schedule = fetch_json(config["schedule_url"], int(config["schedule_timeout_seconds"]))
                last_success = time.monotonic()
            except (OSError, ValueError, KeyError) as exc:
                logging.warning("Schedule check failed: %s", exc)
            if orphan_pid:
                if process_exists(orphan_pid):
                    time.sleep(int(config["poll_seconds"]))
                    continue
                logging.warning("Previous VLC process exited; its showing requires manual review")
                state = {"key": state.get("key"), "status": "failed"}
                write_state(state_path, state)
                orphan_pid = None
            if player.process and player.process.poll() is not None:
                result = player.process.returncode
                player.process = None
                if current_kind == "movie":
                    if result == 0:
                        logging.info("VLC finished %s", current_key)
                        state = {"key": current_key, "status": "completed", "completedAt": time.time()}
                        current_key = None
                        retries = 0
                        write_state(state_path, state)
                    else:
                        logging.error("VLC exited unexpectedly with status %s", result)
                        if retries >= 2:
                            logging.error("Playback recovery exhausted for %s", current_key)
                            state = {"key": current_key, "status": "failed"}
                            current_key = None
                        else:
                            retries += 1
                            current_offset += max(0, int(time.monotonic() - current_started))
                            state = {"key": current_key, "status": "playing", "offset": current_offset}
                            current_key = None
                        write_state(state_path, state)
                elif current_kind in ("trailer", "welcome"):
                    if result != 0:
                        logging.error("Promo clip exited unexpectedly with status %s: %s",
                                      result, current_clip.path if current_clip else "")
                current_kind = None
                current_clip = None
            if not schedule or time.monotonic() - last_success > int(config["schedule_max_age_seconds"]):
                logging.warning("No fresh schedule available; not starting another movie")
                overlay.update()
                time.sleep(int(config["poll_seconds"]))
                continue
            if player.process:
                now = timestamp_in_timezone(time.time(), schedule.get("timezone") or "America/New_York")
                active = active_show(schedule, config, now)
                if current_kind in ("trailer", "welcome"):
                    if current_clip and time.monotonic() - current_started > current_clip.duration + PROMO_CLIP_GRACE_SECONDS:
                        logging.error("Promo clip exceeded its measured duration by %s seconds; stopping %s",
                                      PROMO_CLIP_GRACE_SECONDS, current_clip.path)
                        player.stop()
                        current_kind = None
                        current_clip = None
                        continue
                    up_next = up_next_state(
                        schedule, state, now, active, playing_clip=True,
                    )
                    promo_label = promotion_label_for_clip(current_clip, schedule.get("timezone") or "America/New_York") if current_clip else None
                    overlay.update(up_next, promo_label)
                    time.sleep(int(config["poll_seconds"]))
                    continue

                present = any(show_key(s) == current_key and eligible(s) for s in schedule["shows"])
                if not present:
                    logging.warning("Playing show was removed or closed; stopping playback")
                    player.stop()
                    state = {"key": current_key, "status": "cancelled"}
                    write_state(state_path, state)
                    current_key = None
                    current_kind = None
                else:
                    if active and show_key(active) != current_key:
                        overlap_key = show_key(active)
                        if overlap_warned != overlap_key:
                            logging.warning("Scheduled show %s is waiting for current playback to finish", overlap_key)
                            overlap_warned = overlap_key
                    state = {
                        "key": current_key, "status": "playing",
                        "offset": current_offset + max(0, int(time.monotonic() - current_started)),
                        "pid": player.process.pid,
                    }
                    write_state(state_path, state)
                    overlay.update()
                    time.sleep(int(config["poll_seconds"]))
                    continue

            now = timestamp_in_timezone(time.time(), schedule.get("timezone") or "America/New_York")
            show = active_show(schedule, config, now)
            if state.get("status") == "playing":
                now_epoch = now.timestamp()
                for candidate in schedule["shows"]:
                    window = show_window(candidate, schedule.get("timezone") or "America/New_York") if eligible(candidate) else None
                    if (show_key(candidate) == state.get("key") and window
                            and window[0].timestamp() <= now_epoch < window[1].timestamp() + 7200):
                        show = candidate
                        break
            if show:
                key = show_key(show)
                if key == state.get("key") and state.get("status") in ("completed", "needs_review", "failed", "cancelled"):
                    show = None
            if show:
                key = show_key(show)
                if key != state.get("key") or state.get("status") == "playing":
                    if retry_key != key:
                        retries = 0
                        retry_key = key
                    window = show_window(show, schedule.get("timezone") or "America/New_York")
                    assert window is not None
                    elapsed = max(0, int(now.timestamp() - window[0].timestamp()))
                    offset = elapsed if elapsed > 30 else 0
                    if key == state.get("key") and state.get("status") == "playing":
                        offset = max(0, int(state["offset"]))
                    source = find_playback_source(Path(config["movie_folder"]).expanduser(), str(show["libraryId"]), config)
                    if not source:
                        raise ValueError(f"No local file found for {show['libraryId']} - {show.get('title')}")
                    if source.playlist and offset:
                        logging.error("M3U show %s requires operator review: late start or recovery at %s seconds", key, offset)
                        state = {"key": key, "status": "needs_review"}
                        write_state(state_path, state)
                        time.sleep(int(config["poll_seconds"]))
                        continue
                    player.play(source, offset)
                    current_key = key
                    current_kind = "movie"
                    current_started = time.monotonic()
                    current_offset = offset
                    state = {"key": key, "status": "playing", "offset": offset, "pid": player.process.pid}
                    write_state(state_path, state)
                    overlay.update()
                    time.sleep(int(config["poll_seconds"]))
                    continue

            target_show, _countdown_time, available_seconds, post_show = promotional_context(schedule, state, now)
            up_next = up_next_state(schedule, state, now)
            if target_show and available_seconds > 0:
                gap_key = ("post|" if post_show else "gap|") + show_key(target_show)
                promo_progress.begin_gap(gap_key)
                lineup = build_lineup(
                    schedule, target_show, now,
                    Path(config["trailers_folder"]).expanduser(),
                    Path(config["welcome_clips_folder"]).expanduser(),
                    config["promo_extensions"],
                    available_seconds if post_show else available_seconds + int(config["poll_seconds"]),
                    duration_cache.duration,
                    promo_progress.played,
                )
                total_duration = sum(math.ceil(clip.duration) for clip in lineup)
                target_start = parse_show_time(target_show, "startTime", schedule.get("timezone") or "America/New_York")
                if post_show:
                    planned_start = now.timestamp()
                elif target_start and total_duration:
                    planned_start = target_start.timestamp() - total_duration
                else:
                    planned_start = float("inf")
                if lineup and now.timestamp() >= planned_start:
                    current_clip = lineup[0]
                    promo_progress.mark_started(current_clip.path)
                    player.play_clip(current_clip.path)
                    current_kind = current_clip.kind
                    current_started = time.monotonic()
                    promo_label = promotion_label_for_clip(current_clip, schedule.get("timezone") or "America/New_York")
                    overlay.update(up_next, promo_label)
                    time.sleep(int(config["poll_seconds"]))
                    continue
            overlay.update(up_next)
        except Exception:
            logging.exception("Player cycle failed")
        time.sleep(int(config["poll_seconds"]))


def main() -> int:
    parser = argparse.ArgumentParser(description="RGP Theater VLC playback agent")
    parser.add_argument("--config", default="config.json", help="Path to config JSON")
    parser.add_argument("--check", action="store_true", help="Check scheduled files without starting playback")
    args = parser.parse_args()
    try:
        path = Path(args.config).expanduser()
        return check_readiness(load_config(path)) if args.check else run(path)
    except (OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
