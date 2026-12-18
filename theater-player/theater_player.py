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


def load_config(path: Path) -> Dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        config = json.load(f)
    config.setdefault("poll_seconds", 10)
    config.setdefault("schedule_timeout_seconds", 5)
    config.setdefault("schedule_max_age_seconds", 21600)
    config.setdefault("fullscreen", True)
    config.setdefault("recursive_search", True)
    config.setdefault("media_extensions", [".mp4", ".m4v", ".mov", ".mkv"])
    config.setdefault("state_file", str(path.resolve().parent / "player-state.json"))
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


def find_movie_file(movie_folder: Path, imdb_id: str, config: Dict[str, Any]) -> Optional[Path]:
    matches = []
    movie_extensions = {ext.lower() for ext in config["media_extensions"]} - PLAYLIST_EXTENSIONS
    for path in candidate_files(movie_folder, bool(config["recursive_search"]), movie_extensions):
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
    for path in candidate_files(movie_folder, bool(config["recursive_search"]), PLAYLIST_EXTENSIONS):
        match = IMDB_RE.search(path.name)
        if match and match.group(0).lower() == imdb_id.lower():
            playlists.append(path)
    if len(playlists) > 1:
        raise ValueError(f"Multiple playlists match {imdb_id}: {', '.join(map(str, playlists))}")
    if playlists:
        return parse_playlist(playlists[0], config["media_extensions"])
    movie = find_movie_file(movie_folder, imdb_id, config)
    return PlaybackSource(media=movie) if movie else None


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
    print(f"Checked {checked} scheduled movies; {failures} errors.")
    print("This check does not verify codecs, complete file integrity, display, or audio output.")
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
    orphan_pid = state.get("pid") if state.get("status") == "playing" else None
    if not isinstance(orphan_pid, int) or orphan_pid <= 1 or not process_exists(orphan_pid):
        orphan_pid = None
    else:
        logging.error("Previous VLC process %s still exists; waiting to avoid duplicate playback", orphan_pid)
    current_key = None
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
                write_state(state_path, {
                    "key": current_key, "status": "playing",
                    "offset": current_offset + max(0, int(time.monotonic() - current_started)),
                    "pid": player.process.pid,
                })
        except OSError:
            logging.exception("Could not save playback position during shutdown")
        finally:
            player.stop()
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
                if result == 0:
                    logging.info("VLC finished %s", current_key)
                    state = {"key": current_key, "status": "completed"}
                    write_state(state_path, state)
                    current_key = None
                    retries = 0
                else:
                    logging.error("VLC exited unexpectedly with status %s", result)
                    if retries >= 2:
                        logging.error("Playback recovery exhausted for %s", current_key)
                        state = {"key": current_key, "status": "failed"}
                        write_state(state_path, state)
                        current_key = None
                    else:
                        retries += 1
                        current_offset += max(0, int(time.monotonic() - current_started))
                        state = {"key": current_key, "status": "playing", "offset": current_offset}
                        write_state(state_path, state)
                        current_key = None
            if not schedule or time.monotonic() - last_success > int(config["schedule_max_age_seconds"]):
                logging.warning("No fresh schedule available; not starting another movie")
                time.sleep(int(config["poll_seconds"]))
                continue
            # Do not cut an ongoing movie because the published runtime is short.
            if player.process:
                present = any(show_key(s) == current_key and eligible(s) for s in schedule["shows"])
                if not present:
                    logging.warning("Playing show was removed or closed; stopping playback")
                    player.stop()
                    state = {"key": current_key, "status": "cancelled"}
                    write_state(state_path, state)
                    current_key = None
                else:
                    overlapping = active_show(schedule, config)
                    if overlapping and show_key(overlapping) != current_key:
                        overlap_key = show_key(overlapping)
                        if overlap_warned != overlap_key:
                            logging.warning("Scheduled show %s is waiting for current playback to finish", overlap_key)
                            overlap_warned = overlap_key
                    state = {
                        "key": current_key, "status": "playing",
                        "offset": current_offset + max(0, int(time.monotonic() - current_started)),
                        "pid": player.process.pid,
                    }
                    write_state(state_path, state)
                    time.sleep(int(config["poll_seconds"]))
                    continue
            show = None
            if state.get("status") == "playing":
                timezone_name = schedule.get("timezone") or "America/New_York"
                now = time.time()
                for candidate in schedule["shows"]:
                    window = show_window(candidate, timezone_name) if eligible(candidate) else None
                    if (show_key(candidate) == state.get("key") and window
                            and window[0].timestamp() <= now < window[1].timestamp() + 7200):
                        show = candidate
                        break
            if not show:
                show = active_show(schedule, config)
            if show:
                key = show_key(show)
                if key != state.get("key") or state.get("status") == "playing":
                    if retry_key != key:
                        retries = 0
                        retry_key = key
                    window = show_window(show, schedule.get("timezone") or "America/New_York")
                    assert window is not None
                    elapsed = max(0, int(time.time() - window[0].timestamp()))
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
                    current_started = time.monotonic()
                    current_offset = offset
                    state = {"key": key, "status": "playing", "offset": offset, "pid": player.process.pid}
                    write_state(state_path, state)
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
