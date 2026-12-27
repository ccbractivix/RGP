#!/usr/bin/env python3
"""Scheduled local VLC playback for the theater."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import random
import signal
import stat
import subprocess
import sys
import threading
import time
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Dict, Iterable, Optional
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from verified_clip import VerifiedClipServer, load_verified_clip
from control_room import ControlRoom, runtime_seconds
from camera_snapshots import CameraSnapshots
from shutdown_runtime import check_shutdown, other_vlc_running, read_power_schedule, request_power_off


IMDB_RE = re.compile(r"tt\d{7,8}", re.IGNORECASE)
PLAYLIST_EXTENSIONS = {".m3u", ".m3u8"}
PROMOTION_HORIZON_DAYS = 6
PROMO_START_CUTOFF_SECONDS = 61
PROMO_CLIP_GRACE_SECONDS = 120
UNKNOWN_RUNTIME_START_WINDOW_SECONDS = 15 * 60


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
    config.setdefault("additional_trailers_folders", [])
    if (not isinstance(config["additional_trailers_folders"], list)
            or any(not isinstance(folder, str) or not folder.strip()
                   for folder in config["additional_trailers_folders"])):
        raise ValueError("additional_trailers_folders must be a list of nonempty paths")
    config.setdefault("welcome_clips_folder", str(Path(config["movie_folder"]).expanduser() / "Welcome Clips"))
    config.setdefault("overlay_display_name", "")
    config.setdefault("playback_overlay_executable", str(path.resolve().parent / "playback-overlay"))
    config.setdefault("media_duration_executable", str(path.resolve().parent / "media-duration"))
    config.setdefault("playback_overlay_state_file", str(path.resolve().parent / "playback-overlay-state.json"))
    config.setdefault("trailer_duration_cache_file", str(path.resolve().parent / "trailer-duration-cache.json"))
    config.setdefault("trailer_settings_url", "")
    config.setdefault("trailer_inventory_url", "")
    config.setdefault("player_sync_token", "")
    config.setdefault("trailer_settings_cache_file", str(path.resolve().parent / "trailer-settings.json"))
    config.setdefault("actual_end_times_file", str(path.resolve().parent / "actual-end-times.json"))
    config.setdefault("controlled_media_folder", str(path.resolve().parent / "controlled-media"))
    config.setdefault("control_room_enabled", False)
    config.setdefault("control_room_url", "")
    config.setdefault("control_room_display_name", "")
    config.setdefault("control_room_executable", str(path.resolve().parent / "control-room"))
    config.setdefault("control_room_state_file", str(path.resolve().parent / "control-room-state.json"))
    config.setdefault("control_room_history_file", str(path.resolve().parent / "control-room-history.json"))
    config.setdefault("camera_enabled", False)
    config.setdefault("camera_snapshot_folder", str(Path.home() / "Documents/TheaterPlayer/Snapshots"))
    config.setdefault("camera_capture_executable", str(path.resolve().parent / "Theater Camera.app/Contents/MacOS/camera-capture"))
    config.setdefault("camera_timezone", "America/New_York")
    config.setdefault("camera_upload_url", "")
    config.setdefault("experimental_observed_movies", False)
    config.setdefault("experimental_shutdown_enabled", False)
    for key in ("experimental_observed_movies", "experimental_shutdown_enabled"):
        if type(config[key]) is not bool:
            raise ValueError(f"{key} must be true or false")
    if config["experimental_observed_movies"] or config["experimental_shutdown_enabled"]:
        raise ValueError("Experimental observed playback and shutdown are disabled: video output is not verified")
    if type(config["camera_enabled"]) is not bool:
        raise ValueError("camera_enabled must be true or false")
    if config["camera_enabled"]:
        ZoneInfo(config["camera_timezone"])
        if config["camera_upload_url"]:
            camera_url = urlsplit(config["camera_upload_url"])
            if (camera_url.scheme != "https" or not camera_url.hostname
                    or camera_url.username or camera_url.password or camera_url.query
                    or camera_url.fragment or not config["player_sync_token"]):
                raise ValueError("Camera upload requires a plain HTTPS URL and player sync token")
    if type(config["control_room_enabled"]) is not bool:
        raise ValueError("control_room_enabled must be true or false")
    if config["control_room_enabled"] and not config["control_room_display_name"]:
        raise ValueError("Set control_room_display_name before enabling the control room")
    if config["control_room_enabled"] and (
        urlsplit(config["control_room_url"]).scheme != "https"
        or not urlsplit(config["control_room_url"]).hostname
        or not config["player_sync_token"]
    ):
        raise ValueError("Control room requires an HTTPS feed URL and player sync token")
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


def fetch_player_json(url: str, token: str, timeout: int) -> Dict[str, Any]:
    request = Request(url, headers={"Authorization": f"Bearer {token}"})
    with urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid player metadata response")
    return data


def clip_identity(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as media:
        for chunk in iter(lambda: media.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def trailer_folders(config: Dict[str, Any]) -> list[Path]:
    primary = config.get("trailers_folder")
    if not primary:
        primary = str(Path(config["movie_folder"]).expanduser() / "Trailers")
    return [Path(folder).expanduser() for folder in [primary, *config.get("additional_trailers_folders", [])]]


def inventory_payload(trailers_folder: Path | list[Path], extensions: Iterable[str], duration_for: Any) -> tuple[list[dict[str, Any]], bool]:
    items = []
    seen = set()
    complete = True
    wanted = {ext.lower() for ext in extensions} - PLAYLIST_EXTENSIONS
    files = []
    def scan_error(error: OSError) -> None:
        raise error
    folders = [trailers_folder] if isinstance(trailers_folder, Path) else trailers_folder
    for folder in folders:
        try:
            if not folder.is_dir():
                raise OSError(f"Trailer directory unavailable: {folder}")
            before = len(files)
            for root, _dirs, names in os.walk(folder, onerror=scan_error):
                for name in names:
                    path = Path(root) / name
                    if path.suffix.lower() in wanted:
                        files.append(path)
            if len(files) == before:
                logging.warning("No trailer files found in %s; inventory scan is not authoritative", folder)
                complete = False
        except OSError:
            logging.exception("Trailer inventory scan incomplete")
            complete = False
    if not files:
        # An empty mountpoint is indistinguishable from an unavailable drive.
        logging.warning("No trailer files found; inventory scan is not authoritative")
        complete = False
    for path in files:
        try:
            fingerprint = clip_fingerprint(path)
            identity = clip_identity(path)
            if clip_fingerprint(path) != fingerprint:
                complete = False
                continue
        except OSError:
            logging.exception("Could not identify trailer file: %s", path)
            complete = False
            try:
                stat = path.stat()
            except OSError:
                continue
            seed = f"unreadable\0{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}".encode()
            identity = hashlib.sha256(seed).hexdigest()
            if identity in seen:
                continue
            seen.add(identity)
            match = IMDB_RE.search(path.name)
            items.append({
                "clipId": identity, "libraryId": match.group(0).lower() if match else None,
                "filename": path.name, "durationSec": None, "state": "unreadable",
            })
            continue
        if identity in seen:
            continue
        seen.add(identity)
        match = IMDB_RE.search(path.name)
        try:
            duration = duration_for(path)
            if clip_fingerprint(path) != fingerprint:
                complete = False
                continue
            state = "available"
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            duration, state = None, "unreadable"
            logging.exception("Could not inspect trailer: %s", path)
        items.append({
            "clipId": identity, "libraryId": match.group(0).lower() if match else None,
            "filename": path.name, "durationSec": duration, "state": state,
        })
    return items, complete


def sync_inventory(config: Dict[str, Any], duration_for: Any, should_stop: Any = lambda: False) -> bool:
    token = config.get("player_sync_token")
    url = config.get("trailer_inventory_url")
    clips, complete = inventory_payload(trailer_folders(config), config["promo_extensions"], duration_for)
    if should_stop():
        return False
    if not token or not url:
        return complete
    body = json.dumps({"scanId": str(time.time_ns()), "complete": complete, "clips": clips}).encode()
    request = Request(url, data=body, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
    }, method="POST")
    with urlopen(request, timeout=int(config["schedule_timeout_seconds"])) as response:
        if response.status >= 300:
            raise OSError(f"Inventory sync returned HTTP {response.status}")
    return complete


def fetch_trailer_settings(config: Dict[str, Any]) -> Dict[str, Any]:
    path = Path(config["trailer_settings_cache_file"]).expanduser()
    data = {}
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if settings_fresh(cached, time.time(), int(config["schedule_max_age_seconds"])):
                data = cached
        except (OSError, ValueError, TypeError):
            logging.warning("Ignoring invalid trailer settings cache")
    try:
        fresh = fetch_player_json(config["trailer_settings_url"], config["player_sync_token"],
                                  int(config["schedule_timeout_seconds"]))
        fresh["cachedAt"] = time.time()
        if not settings_fresh(fresh, fresh["cachedAt"], int(config["schedule_max_age_seconds"])):
            raise ValueError("Invalid trailer settings")
        write_state(path, fresh)
        return fresh
    except (OSError, ValueError, KeyError) as error:
        logging.warning("Trailer settings sync failed: %s", error)
        return data


def settings_fresh(settings: Any, now: float, max_age: int) -> bool:
    if not isinstance(settings, dict):
        return False
    cached = settings.get("cachedAt")
    return (isinstance(cached, (int, float)) and math.isfinite(cached)
            and 0 <= now - cached <= max_age
            and all(isinstance(settings.get(key), list) for key in ("titles", "clips", "mainFeatures"))
            and all(isinstance(item, dict) for key in ("titles", "clips", "mainFeatures")
                    for item in settings[key]))


def apply_trailer_settings(schedule: Dict[str, Any], settings: Dict[str, Any],
                           now: float, max_age: int) -> None:
    valid = settings_fresh(settings, now, max_age)
    flags = {
        item["id"].lower(): item["kidFriendlyTrailersOnly"]
        for item in settings.get("titles", [])
        if isinstance(item.get("id"), str) and type(item.get("kidFriendlyTrailersOnly")) is bool
    } if valid else {}
    for show in schedule.get("shows", []):
        show["kidFriendlyTrailersOnly"] = flags.get(str(show.get("libraryId", "")).lower())
    schedule["trailerSettings"] = settings if valid else {}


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


def show_window(show: Dict[str, Any], timezone_name: str) -> Optional[tuple[datetime, Optional[datetime]]]:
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
        # endTime is not a runtime.  An unknown runtime deliberately has no guessed end.
        end = None
    return start, end


def eligible(show: Dict[str, Any]) -> bool:
    return (not show.get("blockedByClosure")
            and bool(re.fullmatch(r"tt\d{7,8}(?::v\d+)?", str(show.get("libraryId", "")), re.IGNORECASE)))


def base_movie_id(value: Any) -> str:
    match = IMDB_RE.search(str(value or ""))
    return match.group(0).lower() if match else str(value or "").lower()


def show_key(show: Dict[str, Any]) -> str:
    return f"|{show.get('date')}|{show.get('startTime')}|{show.get('libraryId')}"


def active_show(schedule: Dict[str, Any], config: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    current = now or now_in_timezone(timezone_name)
    active = []
    for show in schedule["shows"]:
        window = show_window(show, timezone_name) if eligible(show) else None
        if window:
            start, end = window
            if start.timestamp() <= current.timestamp() and (
                current.timestamp() < end.timestamp() if end is not None
                else current.timestamp() - start.timestamp() < UNKNOWN_RUNTIME_START_WINDOW_SECONDS
            ):
                active.append((start.timestamp(), show))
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


def promo_files(folder: Path, extensions: Iterable[str]) -> list[Path]:
    if not folder.is_dir():
        return []
    wanted = {ext.lower() for ext in extensions}
    files = []
    def failed(error: OSError) -> None:
        raise error
    for root, _dirs, names in os.walk(folder, onerror=failed):
        files.extend(Path(root) / name for name in names if Path(name).suffix.lower() in wanted)
    return files


def library_files(
    movie_folder: Path,
    recursive: bool,
    extensions: Iterable[str],
    config: Dict[str, Any],
) -> Iterable[Path]:
    excluded = (
        *(folder.resolve() for folder in trailer_folders({**config, "movie_folder": str(movie_folder)})),
        Path(config.get("welcome_clips_folder", movie_folder / "Welcome Clips")).expanduser().resolve(),
    )
    wanted = {ext.lower() for ext in extensions}
    def failed(error: OSError) -> None:
        raise error
    for root, dirs, names in os.walk(movie_folder, onerror=failed):
        dirs[:] = [name for name in dirs if recursive and not any(
            (Path(root) / name).resolve().is_relative_to(folder) for folder in excluded
        )]
        for name in names:
            path = Path(root) / name
            if path.suffix.lower() in wanted and path.is_file():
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
    identity: str = ""
    fingerprint: Optional[tuple[int, ...]] = None
    verified_data: Optional[bytes] = None


def clip_fingerprint(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_mode, stat.st_size,
            stat.st_mtime_ns, stat.st_ctime_ns)


def _safe_staged_name(identity: str, source: Path) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", source.name)[:180] or "media"
    return f"{identity[:32]}-{safe_name}"


def cleanup_controlled_media(
    staging_folder: Path,
    retain: int = 128,
    max_age_seconds: int = 30 * 24 * 3600,
    protected_paths: Optional[Iterable[Path]] = None,
) -> None:
    try:
        files = [path for path in staging_folder.iterdir()
                 if re.match(r"^\.?[0-9a-f]{32}-", path.name) and path.is_file()]
    except OSError:
        return
    protected = {path.expanduser().resolve() for path in (protected_paths or ())}
    cutoff = time.time() - max_age_seconds
    def modified(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0
    files.sort(key=modified, reverse=True)
    for index, path in enumerate(files):
        try:
            if path.resolve() not in protected and (index >= retain or path.stat().st_mtime < cutoff):
                path.unlink(missing_ok=True)
        except OSError:
            logging.warning("Could not remove stale controlled media snapshot: %s", path)


def stage_controlled_media(source: Path, identity: str, staging_folder: Path) -> Path:
    """Copy media into an immutable, private snapshot and verify its content identity.

    VLC is given the staged path, never the staff-controlled source path.  A staged
    snapshot is content-addressed and is therefore never reused after replacement.
    """
    if not identity or not re.fullmatch(r"[0-9a-f]{64}", str(identity), re.IGNORECASE):
        raise ValueError("A stable content identity is required for controlled media")
    source = source.expanduser()
    try:
        source_stat = source.lstat()
        if not stat.S_ISREG(source_stat.st_mode):
            raise OSError(f"Controlled media source is not a regular file: {source}")
        if clip_identity(source) != identity:
            raise ValueError(f"Controlled media changed before staging: {source}")
    except (OSError, ValueError):
        raise

    staging_folder = staging_folder.expanduser()
    staging_folder.mkdir(parents=True, exist_ok=True)
    try:
        staging_folder.chmod(0o700)
    except OSError:
        logging.warning("Could not restrict controlled media directory permissions: %s", staging_folder)

    # Already-staged snapshots are never copied again or given a nested name.
    if source.parent.expanduser().resolve() == staging_folder.resolve():
        try:
            source_stat = source.lstat()
            if stat.S_ISREG(source_stat.st_mode) and clip_identity(source) == identity:
                source.chmod(0o400)
                return source
        except (OSError, ValueError):
            pass

    staged = staging_folder / _safe_staged_name(identity.lower(), source)
    try:
        staged_stat = staged.lstat()
        if stat.S_ISREG(staged_stat.st_mode) and clip_identity(staged) == identity:
            staged.chmod(0o400)
            return staged
    except (OSError, ValueError):
        pass

    temporary = staging_folder / f".{staged.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with source.open("rb") as source_file, temporary.open("xb") as staged_file:
            shutil.copyfileobj(source_file, staged_file, length=1024 * 1024)
            staged_file.flush()
            os.fsync(staged_file.fileno())
        if clip_identity(temporary) != identity:
            raise ValueError(f"Controlled media changed while staging: {source}")
        if clip_identity(source) != identity:
            raise ValueError(f"Controlled media changed after staging: {source}")
        temporary.chmod(0o400)
        os.replace(temporary, staged)
        if clip_identity(staged) != identity:
            raise ValueError(f"Staged controlled media failed verification: {staged}")
        staged.chmod(0o400)
        return staged
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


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
        fingerprint = clip_fingerprint(media)
        key = str(media.resolve())
        cached = self.entries.get(key)
        if isinstance(cached, dict) and cached.get("fingerprint") == list(fingerprint):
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
        if clip_fingerprint(media) != fingerprint:
            raise ValueError(f"Media changed while measuring duration: {media}")
        self.entries[key] = {"fingerprint": list(fingerprint), "duration": duration}
        self._save(key)
        return duration

    def _save(self, key: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(
            f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        with self.path.with_name(self.path.name + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                cached = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(cached, dict):
                    cached = {}
            except (OSError, ValueError):
                cached = {}
            cached[key] = self.entries[key]
            try:
                with temporary.open("w", encoding="utf-8") as output:
                    json.dump(cached, output)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)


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
        self.promo_target: Optional[str] = None
        self.promo_pid: Optional[int] = None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.gap_key = data.get("gapKey") if isinstance(data.get("gapKey"), str) else None
                    clips = data.get("played")
                    if isinstance(clips, list) and all(isinstance(item, str) for item in clips):
                        self.played = set(clips)
                    if isinstance(data.get("promoTarget"), str):
                        self.promo_target = data["promoTarget"]
                    if isinstance(data.get("promoPid"), int) and data["promoPid"] > 1:
                        self.promo_pid = data["promoPid"]
            except (OSError, json.JSONDecodeError):
                logging.warning("Could not read trailer progress file: %s", path, exc_info=True)

    def begin_gap(self, gap_key: str) -> None:
        if self.gap_key == gap_key:
            return
        self.gap_key = gap_key
        self.played.clear()
        self._save()

    def mark_started(self, identity: str) -> None:
        self.played.add(identity)
        self._save()

    def has_played(self, identity: str) -> bool:
        return identity in self.played

    def reset_paths(self, identities: Iterable[str]) -> None:
        self.played.difference_update(identities)
        self._save()

    def set_promo(self, target: Optional[str], pid: Optional[int] = None) -> None:
        self.promo_target, self.promo_pid = target, pid
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as output:
            json.dump({"gapKey": self.gap_key, "played": sorted(self.played),
                       "promoTarget": self.promo_target, "promoPid": self.promo_pid}, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.path)


def promotion_targets(
    schedule: Dict[str, Any],
    target_show: Dict[str, Any],
    now: datetime,
) -> list[Dict[str, Any]]:
    timezone_name = schedule.get("timezone") or "America/New_York"
    target_start = parse_show_time(target_show, "startTime", timezone_name)
    if not target_start:
        return []
    target_id = base_movie_id(target_show.get("libraryId"))
    all_shows = [s for s in schedule.get("shows", []) if eligible(s)]
    end_by_show = {}
    for show in all_shows:
        end = show_window(show, timezone_name)
        actual_end = (schedule.get("actualEndTimes") or {}).get(show_key(show))
        end_by_show[id(show)] = (
            datetime.fromtimestamp(actual_end, ZoneInfo(timezone_name))
            if isinstance(actual_end, (int, float)) and math.isfinite(actual_end)
            else end[1] if end and end[1] else None
        )
    grouped: Dict[tuple[str, int, int], list[tuple[datetime, Dict[str, Any]]]] = {}
    for show in all_shows:
        start = parse_show_time(show, "startTime", timezone_name)
        if not start:
            continue
        week = start.date().isocalendar()
        grouped.setdefault((base_movie_id(show["libraryId"]), week.year, week.week), []).append((start, show))
    most_recent_past: Dict[str, tuple[datetime, Dict[str, Any]]] = {}
    for show in all_shows:
        start = parse_show_time(show, "startTime", timezone_name)
        if not start or start.timestamp() > now.timestamp():
            continue
        key = base_movie_id(show["libraryId"])
        if key not in most_recent_past or start.timestamp() > most_recent_past[key][0].timestamp():
            most_recent_past[key] = (start, show)
    targets = []
    for show in all_shows:
        start = parse_show_time(show, "startTime", timezone_name)
        if not start or start.timestamp() <= now.timestamp():
            continue
        if base_movie_id(show.get("libraryId")) == target_id:
            continue
        if show.get("blockedByClosure"):
            continue
        day_delta = (start.date() - now.date()).days
        if not 0 <= day_delta <= PROMOTION_HORIZON_DAYS:
            continue
        movie_id = base_movie_id(show["libraryId"])
        week_key = (movie_id, start.date().isocalendar().year, start.date().isocalendar().week)
        weekly = grouped[week_key]
        last_start, last_show = max(weekly, key=lambda pair: pair[0].timestamp())
        last_end = end_by_show.get(id(last_show))
        prior = most_recent_past.get(movie_id)
        if prior:
            prior_week = prior[0].date().isocalendar()
            prior_weekly = grouped.get((movie_id, prior_week.year, prior_week.week), [])
            if prior_weekly:
                past_last_start, past_last_show = max(prior_weekly, key=lambda pair: pair[0].timestamp())
                monday = datetime.combine(
                    past_last_start.date() + timedelta(days=7 - past_last_start.weekday()),
                    datetime.min.time(), past_last_start.tzinfo,
                )
                if past_last_start.timestamp() <= now.timestamp() < monday.timestamp():
                    past_end = end_by_show.get(id(past_last_show))
                    if past_end is None or (
                        now.timestamp() >= past_end.timestamp()
                        and now.timestamp() < past_end.timestamp() + 24 * 3600
                    ):
                        continue
        # An unknown end cannot safely release a title for promotion.
        if last_start.timestamp() <= now.timestamp():
            if last_end is None:
                continue
            if now.timestamp() >= last_end.timestamp():
                next_monday = last_start.date() + timedelta(days=7 - last_start.weekday())
                monday_start = datetime.combine(next_monday, datetime.min.time(), last_start.tzinfo)
                release_at = min(last_end.timestamp() + 24 * 3600, monday_start.timestamp())
                if now.timestamp() < release_at:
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
    trailers_folder: Path | list[Path],
    welcome_folder: Path,
    extensions: Iterable[str],
    available_seconds: int,
    duration_for: Any,
    already_played: Optional[set[str]] = None,
    allow_trailers: bool = True,
) -> list[PromoClip]:
    if available_seconds <= 0:
        return []
    trailer_extensions = {ext.lower() for ext in extensions} - PLAYLIST_EXTENSIONS
    trailer_clips: list[PromoClip] = []
    approved_map = {c.get("clipId"): c for c in (schedule.get("trailerSettings") or {}).get("clips", [])}
    feature_clips: list[PromoClip] = []
    folders = [trailers_folder] if isinstance(trailers_folder, Path) else trailers_folder
    trailer_files = [path for folder in folders for path in promo_files(folder, trailer_extensions)] if allow_trailers else []
    seen_trailers: set[str] = set()
    targets = promotion_targets(schedule, target_show, now)
    feature_id = None
    for marker in (schedule.get("trailerSettings") or {}).get("mainFeatures", []):
        if marker.get("date") != target_show.get("date"):
            continue
        if any(show.get("date") == marker.get("date")
               and str(show.get("startTime", ""))[:8] == str(marker.get("startTime", ""))[:8]
               and show.get("libraryId") == marker.get("libraryId") and eligible(show)
               for show in schedule.get("shows", [])):
            feature_id = base_movie_id(marker.get("libraryId"))
            break
    targets.sort(key=lambda show: base_movie_id(show.get("libraryId")) != feature_id)
    for show in targets:
        imdb_id = base_movie_id(show.get("libraryId"))
        for path in trailer_files:
            if already_played and str(path.resolve()) in already_played:
                continue
            match = IMDB_RE.search(path.name)
            if not match or match.group(0).lower() != imdb_id:
                continue
            try:
                fingerprint = clip_fingerprint(path)
                clip_id = clip_identity(path)
            except OSError:
                continue
            if already_played and clip_id in already_played:
                continue
            if clip_id in seen_trailers:
                continue
            seen_trailers.add(clip_id)
            approval = approved_map.get(clip_id)
            if not approval or approval.get("disabled") is not False or approval.get("state") != "available":
                continue
            if type(target_show.get("kidFriendlyTrailersOnly")) is not bool:
                continue
            if target_show.get("kidFriendlyTrailersOnly") and approval.get("childApproved") is not True:
                continue
            try:
                duration = duration_for(path)
                if clip_fingerprint(path) != fingerprint:
                    continue
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                logging.exception("Skipping trailer with unreadable duration: %s", path)
                continue
            clip = PromoClip(
                path=path, duration=duration, kind="trailer",
                title=str(show.get("title") or imdb_id), next_show=show,
                identity=clip_id, fingerprint=fingerprint,
            )
            (feature_clips if imdb_id == feature_id else trailer_clips).append(clip)
    trailer_clips.sort(key=lambda clip: (
        clip.next_show.get("date", ""), str(clip.next_show.get("startTime", "")), str(clip.path)
    ))
    random.shuffle(feature_clips)
    reserved = next((clip for clip in feature_clips if math.ceil(clip.duration) <= available_seconds), None)
    selected_trailers = _pack_clips(trailer_clips, available_seconds - (math.ceil(reserved.duration) if reserved else 0))
    if reserved:
        selected_trailers.append(reserved)
    remaining = available_seconds - sum(math.ceil(clip.duration) for clip in selected_trailers)

    welcome_clips: list[PromoClip] = []
    if welcome_folder.is_dir():
        welcome_paths = promo_files(welcome_folder, trailer_extensions)
        random.shuffle(welcome_paths)
        seen_welcome: set[str] = set()
        for path in welcome_paths:
            if already_played and str(path.resolve()) in already_played:
                continue
            try:
                fingerprint = clip_fingerprint(path)
                clip_id = clip_identity(path)
                if already_played and clip_id in already_played:
                    continue
                if clip_id in seen_welcome:
                    continue
                seen_welcome.add(clip_id)
                duration = duration_for(path)
                if clip_fingerprint(path) != fingerprint:
                    continue
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                logging.exception("Skipping welcome clip with unreadable duration: %s", path)
                continue
            welcome_clips.append(PromoClip(path=path, duration=duration, kind="welcome",
                                           identity=clip_id, fingerprint=fingerprint))
    if available_seconds <= PROMO_START_CUTOFF_SECONDS:
        selected_trailers = []
        remaining = available_seconds
    selected_welcome = welcome_clips
    return selected_trailers + selected_welcome


@dataclass(frozen=True)
class WorkerSnapshot:
    schedule_json: bytes = b""
    schedule_at: float = 0.0
    settings_json: bytes = b"{}"
    scan_complete: bool = False


@dataclass(frozen=True)
class PlanRequest:
    key: tuple
    schedule_json: bytes
    target_key: str
    now: float
    available_seconds: int
    played: frozenset[str]


@dataclass(frozen=True)
class PlanResult:
    key: tuple
    clips: tuple[PromoClip, ...]
    exhausted_welcome: tuple[str, ...] = ()


class PlaybackWorker:
    """Independent bounded fetch and media workers publish immutable values."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self._fetch_snapshot = WorkerSnapshot()
        self._scan_complete = False
        self.request: Optional[PlanRequest] = None
        self.plan: Optional[PlanResult] = None
        self.running = True
        self._stopped = threading.Event()
        self.allow_preparation = False
        self.schedule_thread = threading.Thread(target=self._fetch, name="theater-schedule-worker", daemon=True)
        self.scan_thread = threading.Thread(target=self._scan, name="theater-inventory-worker", daemon=True)
        self.thread = threading.Thread(target=self._run, name="theater-media-worker", daemon=True)
        self.schedule_thread.start()
        self.scan_thread.start()
        self.thread.start()

    @property
    def snapshot(self) -> WorkerSnapshot:
        fetched = self._fetch_snapshot
        return WorkerSnapshot(fetched.schedule_json, fetched.schedule_at, fetched.settings_json, self._scan_complete)

    def stop(self) -> None:
        self.running = False
        self._stopped.set()

    def _fetch(self) -> None:
        config = self.config
        next_schedule = next_settings = 0.0
        while self.running:
            now = time.monotonic()
            if now >= next_schedule:
                try:
                    schedule = fetch_json(config["schedule_url"], int(config["schedule_timeout_seconds"]))
                    schedule.pop("generatedAt", None)
                    if self.running:
                        self._fetch_snapshot = WorkerSnapshot(
                            json.dumps(schedule, sort_keys=True).encode(), time.monotonic(),
                            self._fetch_snapshot.settings_json,
                        )
                except Exception:
                    logging.exception("Schedule check failed")
                next_schedule = time.monotonic() + int(config["poll_seconds"])
            if not self.running:
                break
            now = time.monotonic()
            if now >= next_settings and config.get("trailer_settings_url") and config.get("player_sync_token"):
                try:
                    settings = fetch_trailer_settings(config)
                    if self.running:
                        self._fetch_snapshot = WorkerSnapshot(self._fetch_snapshot.schedule_json,
                                                             self._fetch_snapshot.schedule_at,
                                                             json.dumps(settings, sort_keys=True).encode())
                except Exception:
                    logging.exception("Trailer settings refresh failed")
                next_settings = time.monotonic() + 60
            if not self.running:
                break
            self._stopped.wait(0.25)

    def _scan(self) -> None:
        """Run inventory discovery in its own fixed thread, never in media planning."""
        config = self.config
        duration_cache = DurationCache(
            Path(config["trailer_duration_cache_file"]).expanduser(),
            Path(config["media_duration_executable"]).expanduser(),
        )
        next_scan = 0.0
        while self.running:
            if time.monotonic() >= next_scan:
                self._scan_complete = False
                self.plan = None
                complete = False
                try:
                    complete = sync_inventory(config, duration_cache.duration, lambda: not self.running)
                except Exception:
                    logging.exception("Trailer inventory sync failed")
                if self.running:
                    self._scan_complete = bool(complete)
                    self.plan = None
                next_scan = time.monotonic() + 300
            if not self.running:
                break
            self._stopped.wait(0.25)

    def _run(self) -> None:
        config = self.config
        duration_cache = DurationCache(
            Path(config["trailer_duration_cache_file"]).expanduser(),
            Path(config["media_duration_executable"]).expanduser(),
        )
        while self.running:
            request = self.request
            if self.allow_preparation and request and (not self.plan or self.plan.key != request.key):
                try:
                    schedule = json.loads(request.schedule_json)
                    target = next((show for show in schedule.get("shows", [])
                                   if show_key(show) == request.target_key), None)
                    if target:
                        tz = schedule.get("timezone") or "America/New_York"
                        args = (schedule, target, timestamp_in_timezone(request.now, tz),
                                trailer_folders(config),
                                Path(config["welcome_clips_folder"]).expanduser(),
                                config["promo_extensions"], request.available_seconds,
                                duration_cache.duration)
                        lineup = build_lineup(*args, set(request.played), allow_trailers=self._scan_complete)
                        exhausted = ()
                        if not lineup:
                            full = build_lineup(*args, set(), allow_trailers=self._scan_complete)
                            welcome = tuple(clip.identity for clip in full if clip.kind == "welcome")
                            if welcome and all(identity in request.played for identity in welcome):
                                exhausted = welcome
                        controlled_clips = []
                        for c in lineup:
                            try:
                                data = load_verified_clip(c.path, c.identity)
                                if clip_fingerprint(c.path) != c.fingerprint:
                                    raise ValueError(f"Clip changed while preparing: {c.path}")
                                controlled_clips.append(PromoClip(
                                    c.path, c.duration, c.kind, c.title,
                                    MappingProxyType({
                                        key: value for key, value in c.next_show.items()
                                        if isinstance(value, (str, int, float, bool, type(None)))
                                    }) if c.next_show else None,
                                    c.identity, c.fingerprint, data,
                                ))
                                break
                            except Exception:
                                logging.exception("Could not prepare promo media: %s", c.path)
                        clips = tuple(controlled_clips)
                        if self.running and self.request == request:
                            self.plan = PlanResult(request.key, clips, exhausted)
                except Exception:
                    logging.exception("Promo planning failed")
                    if self.running and self.request == request:
                        self.plan = PlanResult(request.key, ())
            if not self.running:
                break
            self._stopped.wait(0.25)


def countdown_label(next_start: Optional[datetime], now: datetime) -> Optional[str]:
    if not next_start:
        return None
    remaining = int(next_start.timestamp() - now.timestamp())
    if remaining < 0:
        return "Starting soon"
    minutes, seconds = divmod(remaining, 60)
    return f"Next movie starts in {minutes:02d}:{seconds:02d}"


def wait_for_promo(process: subprocess.Popen) -> None:
    try:
        process.wait(timeout=0.25)
    except subprocess.TimeoutExpired:
        pass


def format_next_show(show: Dict[str, Any], timezone_name: str) -> Optional[str]:
    start = parse_show_time(show, "startTime", timezone_name)
    if not start:
        return None
    hour = start.strftime("%I").lstrip("0") or "12"
    return f"Next Showing: {start.strftime('%A')} {hour}:{start.strftime('%M %p')}"


def schedule_entries(schedule: Dict[str, Any]) -> list[tuple[datetime, Optional[datetime], Dict[str, Any]]]:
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
    expected_clip_end: Optional[float] = None,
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
        if (start.date() != now.date() or not earlier_today) and start.timestamp() - now.timestamp() > 900:
            return None
    elif not playing_clip:
        return None
    hour = start.strftime("%I").lstrip("0") or "12"
    estimated_end = None
    window = show_window(show, timezone_name)
    if window and window[1]:
        estimated_start = max(start.timestamp(), now.timestamp() if playing_clip else start.timestamp())
        if expected_clip_end is not None and math.isfinite(expected_clip_end):
            estimated_start = max(estimated_start, expected_clip_end)
        end = timestamp_in_timezone(
            estimated_start + window[1].timestamp() - window[0].timestamp(), timezone_name
        )
        end_hour = end.strftime("%I").lstrip("0") or "12"
        day_offset = (end.date() - start.date()).days
        estimated_end = f"{end_hour}:{end.strftime('%M %p')}"
        if day_offset > 0:
            estimated_end += f" (+{day_offset}d)"
    return {
        "title": str(show.get("title") or ""),
        "showtime": f"{hour}:{start.strftime('%M %p')}",
        "startsAt": start.timestamp(),
        "estimatedEnd": estimated_end,
        "libraryId": base_movie_id(show.get("libraryId")),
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
            _prev_start, prev_end, prev_show = same_day_previous[-1]
            completed_at = state.get("completedAt")
            finished = (state.get("status") == "completed"
                        and state.get("key") == show_key(prev_show)
                        and isinstance(completed_at, (int, float))
                        and math.isfinite(completed_at)
                        and _prev_start.timestamp() <= completed_at <= now.timestamp())
            if delta > 0 and (finished or (prev_end is not None and prev_end.timestamp() <= now.timestamp())):
                return show, start, delta, False
        elif 0 < delta <= 15 * 60:
            return show, start, delta, False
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
        "libraryId": base_movie_id(clip.next_show.get("libraryId")),
        "posterUrl": str(clip.next_show.get("posterUrl") or ""),
    }


class VlcController:
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.process: Optional[subprocess.Popen] = None
        self.clip_server: Optional[VerifiedClipServer] = None
        self.observed_movie = False

    def close_clip(self) -> None:
        if self.clip_server:
            self.clip_server.close()
            self.clip_server = None

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None
        self.observed_movie = False
        self.close_clip()

    def play(self, source: PlaybackSource, offset: int = 0) -> None:
        self.stop()
        if self.config.get("experimental_observed_movies"):
            helper = Path(__file__).with_name("observed_movie.py")
            start = source.start if source.playlist else offset
            args = [sys.executable, str(helper), str(source.media), "--start", str(start)]
            if source.stop is not None:
                args.extend(["--stop", str(source.stop)])
            if self.config["fullscreen"]:
                args.append("--fullscreen")
            self.process = subprocess.Popen(args)
            self.observed_movie = True
            logging.info("Starting experimentally observed movie: %s", source.media)
            return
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

    def play_clip(self, clip: PromoClip, record_pid: Callable[[int], None]) -> None:
        self.stop()
        if clip.verified_data is None:
            raise ValueError(f"Clip has not been verified: {clip.path}")
        server = VerifiedClipServer(clip.verified_data, clip.path.suffix)
        args = [str(Path(self.config["vlc_executable"]).expanduser())]
        if self.config["fullscreen"]:
            args.append("--fullscreen")
        args.extend(["--play-and-exit", "--no-video-title-show", "--audio-language=en", server.url])
        logging.info("Starting %s clip: %s", clip.kind, clip.path)
        self.clip_server = server
        read_fd = write_fd = -1
        try:
            read_fd, write_fd = os.pipe()
            gate = (
                "import os,sys; "
                "ready=os.read(int(sys.argv[1]),1); "
                "os.close(int(sys.argv[1])); "
                "ready == b'1' and os.execv(sys.argv[2],sys.argv[2:])"
            )
            self.process = subprocess.Popen(
                [sys.executable, "-c", gate, str(read_fd), *args], pass_fds=(read_fd,)
            )
            os.close(read_fd)
            read_fd = -1
            record_pid(self.process.pid)
            os.write(write_fd, b"1")
        except BaseException:
            self.stop()
            raise
        finally:
            if read_fd != -1:
                os.close(read_fd)
            if write_fd != -1:
                os.close(write_fd)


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


def read_actual_end_times(path: Path) -> Dict[str, float]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(value, dict):
        return {}
    now = time.time()
    cutoff = now - 30 * 24 * 3600
    return {
        key: float(timestamp)
        for key, timestamp in value.items()
        if isinstance(key, str) and isinstance(timestamp, (int, float))
        and math.isfinite(timestamp) and cutoff <= timestamp <= now + 60
    }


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
    if config.get("experimental_observed_movies"):
        library = vlc.parent / "lib" / "libvlc.dylib"
        if (vlc != Path("/Applications/VLC.app/Contents/MacOS/VLC")
                or not library.is_file() or not Path(__file__).with_name("observed_movie.py").is_file()):
            raise ValueError("Experimental movie observer or VLC library is unavailable")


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
        if window[1] is not None and window[1].timestamp() <= now.timestamp():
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
    folders_to_check = [("Trailer", folder) for folder in trailer_folders(config)]
    folders_to_check.append(("Welcome clip", Path(config.get(
        "welcome_clips_folder", movie_folder / "Welcome Clips")).expanduser()))
    for label, folder in folders_to_check:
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
        worker = PlaybackWorker(config)
        try:
            return run_locked(config, state_path, worker)
        finally:
            worker.stop()


def run_locked(config: Dict[str, Any], state_path: Path, worker: PlaybackWorker) -> int:
    dashboard = ControlRoom(config)
    camera = CameraSnapshots(config) if config.get("camera_enabled") else None
    try:
        return run_player_loop(config, state_path, worker, dashboard, camera)
    finally:
        if camera:
            camera.close()
        dashboard.close()


def run_player_loop(config: Dict[str, Any], state_path: Path, worker: PlaybackWorker,
                    dashboard: ControlRoom, camera: Optional[CameraSnapshots]) -> int:
    check_config(config)
    state = read_state(state_path)
    player = VlcController(config)
    overlay = PlaybackOverlay(config)
    progress_path = Path(config.get("promo_progress_file") or state_path.with_name("promo-progress.json")).expanduser()
    promo_progress = PromoProgress(progress_path)
    actual_end_path = Path(config["actual_end_times_file"]).expanduser()
    actual_end_times = read_actual_end_times(actual_end_path)
    unknown_starts_path = state_path.with_name(state_path.name + ".unknown-starts.json")
    unknown_starts = read_state(unknown_starts_path)
    orphan_pid = state.get("pid") if state.get("status") == "playing" else None
    if not isinstance(orphan_pid, int) or orphan_pid <= 1 or not process_exists(orphan_pid):
        orphan_pid = None
    else:
        logging.error("Previous VLC process %s still exists; waiting to avoid duplicate playback", orphan_pid)
    current_key = None
    current_kind = None
    current_title = ""
    current_clip: Optional[PromoClip] = None
    current_promo_target: Optional[str] = None
    pending_promo_target: Optional[str] = promo_progress.promo_target
    orphan_promo_pid = promo_progress.promo_pid
    promo_delayed = False
    retry_key = None
    overlap_warned = None
    current_started = 0.0
    current_offset = 0
    retries = 0
    schedule: Optional[Dict[str, Any]] = None
    last_success = 0.0
    trailer_settings: Dict[str, Any] = {}
    shutdown_candidate = None
    shutdown_check_at = 0.0
    shutdown_attempted = False

    def shutdown(_signum: int, _frame: Any) -> None:
        logging.info("Shutdown requested")
        try:
            if current_key and player.process and player.process.poll() is None:
                if current_kind == "movie":
                    write_state(state_path, {
                        "key": current_key, "status": "playing",
                        "offset": current_offset + max(0, int(time.monotonic() - current_started)),
                        "pid": player.process.pid,
                        "promoDelayed": promo_delayed,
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
            snapshot = worker.snapshot
            if snapshot.schedule_json:
                schedule = json.loads(snapshot.schedule_json)
                last_success = snapshot.schedule_at
                schedule["actualEndTimes"] = actual_end_times
            trailer_settings = json.loads(snapshot.settings_json)
            if schedule:
                apply_trailer_settings(schedule, trailer_settings, time.time(),
                                       int(config["schedule_max_age_seconds"]))
            schedule_fresh = bool(schedule and time.monotonic() - last_success <= int(config["schedule_max_age_seconds"]))
            if camera:
                camera.set_movie(current_key if current_kind == "movie" else None,
                                 current_title, player.process)
            dashboard.publish(
                schedule,
                time.time() - (time.monotonic() - last_success) if last_success else None,
                "waiting_for_previous_vlc" if orphan_pid or orphan_promo_pid else
                "running" if schedule_fresh else "schedule_stale",
                camera.latest() if camera else None,
            )
            if orphan_pid:
                if process_exists(orphan_pid):
                    time.sleep(int(config["poll_seconds"]))
                    continue
                logging.warning("Previous VLC process exited; its showing requires manual review")
                state = {"key": state.get("key"), "status": "failed"}
                write_state(state_path, state)
                orphan_pid = None
            if orphan_promo_pid:
                if process_exists(orphan_promo_pid):
                    time.sleep(int(config["poll_seconds"]))
                    continue
                orphan_promo_pid = None
                promo_progress.set_promo(pending_promo_target)
            if player.process and player.process.poll() is not None:
                result = player.process.returncode
                observed_end = current_kind == "movie" and player.observed_movie and result == 0
                dashboard.ended(result, max(0, time.monotonic() - current_started))
                player.process = None
                player.close_clip()
                if current_kind == "movie":
                    if result == 0 or (player.observed_movie and result == 3):
                        if observed_end:
                            logging.info("Movie end observed for %s", current_key)
                        else:
                            logging.warning("Movie exited without verified completion: %s", current_key)
                        completed_at = time.time()
                        if observed_end and config.get("experimental_shutdown_enabled"):
                            shutdown_candidate = (current_key, time.monotonic())
                            shutdown_check_at = time.monotonic() + 300
                            logging.info("Observed movie end; shutdown preflight begins in five minutes")
                        actual_end_times[current_key] = completed_at
                        write_state(actual_end_path, actual_end_times)
                        state = {"key": current_key, "status": "completed", "completedAt": completed_at}
                        current_key = None
                        retries = 0
                        write_state(state_path, state)
                    elif player.observed_movie and result == 2:
                        logging.warning("Movie stopped before verified completion: %s", current_key)
                        state = {"key": current_key, "status": "cancelled"}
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
                            state = {"key": current_key, "status": "playing", "offset": current_offset,
                                     "promoDelayed": promo_delayed}
                            current_key = None
                        write_state(state_path, state)
                elif current_kind in ("trailer", "welcome"):
                    pending_promo_target = current_promo_target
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
            worker.allow_preparation = True
            if player.process:
                now = timestamp_in_timezone(time.time(), schedule.get("timezone") or "America/New_York")
                active = active_show(schedule, config, now)
                if current_kind in ("trailer", "welcome"):
                    if current_clip and time.monotonic() - current_started > current_clip.duration + PROMO_CLIP_GRACE_SECONDS:
                        logging.error("Promo clip exceeded its measured duration by %s seconds; stopping %s",
                                      PROMO_CLIP_GRACE_SECONDS, current_clip.path)
                        player.stop()
                        dashboard.ended(None, 0, "Promo exceeded the duration-stall limit.")
                        pending_promo_target = current_promo_target
                        current_kind = None
                        current_clip = None
                        continue
                    promo_show = next(
                        (candidate for candidate in schedule["shows"]
                         if show_key(candidate) == current_promo_target and eligible(candidate)),
                        None,
                    )
                    clip_end = None
                    if current_clip:
                        clip_end = now.timestamp() + max(
                            0.0, current_clip.duration - (time.monotonic() - current_started)
                        )
                    up_next = up_next_state(
                        schedule, state, now, promo_show, playing_clip=True,
                        expected_clip_end=clip_end,
                    )
                    promo_label = promotion_label_for_clip(current_clip, schedule.get("timezone") or "America/New_York") if current_clip else None
                    overlay.update(up_next, promo_label)
                    wait_for_promo(player.process)
                    continue

                present = any(show_key(s) == current_key and eligible(s) for s in schedule["shows"])
                if not present:
                    logging.warning("Playing show was removed or closed; stopping playback")
                    if camera:
                        camera.set_movie(None)
                    player.stop()
                    dashboard.ended(None, 0, "Showing was removed or closed.")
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
                        "promoDelayed": promo_delayed,
                    }
                    write_state(state_path, state)
                    overlay.update()
                    time.sleep(int(config["poll_seconds"]))
                    continue

            now = timestamp_in_timezone(time.time(), schedule.get("timezone") or "America/New_York")
            show = active_show(schedule, config, now)
            queued_show = None
            if pending_promo_target:
                queued_show = next((candidate for candidate in schedule["shows"]
                                    if show_key(candidate) == pending_promo_target and eligible(candidate)), None)
                start = parse_show_time(queued_show, "startTime", schedule.get("timezone") or "America/New_York") if queued_show else None
                if not start or start.timestamp() > now.timestamp():
                    pending_promo_target = None
                    queued_show = None
                    promo_progress.set_promo(None)
                else:
                    show = queued_show
            if state.get("status") == "playing":
                now_epoch = now.timestamp()
                for candidate in schedule["shows"]:
                    tz = schedule.get("timezone") or "America/New_York"
                    window = show_window(candidate, tz) if eligible(candidate) else None
                    start = parse_show_time(candidate, "startTime", tz) if eligible(candidate) else None
                    if (show_key(candidate) == state.get("key") and start and window
                            and start.timestamp() <= now_epoch
                            and ((window[1] is None and now_epoch < start.timestamp() + 7200)
                                 or (window[1] is not None and
                                     (state.get("promoDelayed") or
                                      now_epoch < window[1].timestamp() + 7200)))):
                        show = candidate
                        break
            if show:
                key = show_key(show)
                if key == state.get("key") and state.get("status") in ("completed", "failed", "cancelled"):
                    show = None
                elif (show_window(show, schedule.get("timezone") or "America/New_York")[1] is None
                      and key in unknown_starts
                      and not (key == state.get("key") and state.get("status") == "playing")):
                    show = None
            if show:
                key = show_key(show)
                if key != state.get("key") or state.get("status") == "playing":
                    if retry_key != key:
                        retries = 0
                        retry_key = key
                    window = show_window(show, schedule.get("timezone") or "America/New_York")
                    start = parse_show_time(show, "startTime", schedule.get("timezone") or "America/New_York")
                    assert start is not None
                    elapsed = max(0, int(now.timestamp() - start.timestamp()))
                    promo_delayed = bool(queued_show and show_key(queued_show) == key)
                    offset = 0 if promo_delayed else (elapsed if elapsed > 30 else 0)
                    if key == state.get("key") and state.get("status") == "playing":
                        offset = max(0, int(state["offset"]))
                        promo_delayed = bool(state.get("promoDelayed"))
                    source = find_playback_source(Path(config["movie_folder"]).expanduser(), str(show["libraryId"]), config)
                    if not source:
                        raise ValueError(f"No local file found for {show['libraryId']} - {show.get('title')}")
                    if window and window[1] is None and key not in unknown_starts:
                        cutoff = time.time() - 30 * 24 * 3600
                        unknown_starts = {
                            k: v for k, v in unknown_starts.items()
                            if isinstance(v, (int, float)) and math.isfinite(v) and v >= cutoff
                        }
                        unknown_starts[key] = time.time()
                        # At-most-once takes priority over automatically replaying after a crash.
                        write_state(unknown_starts_path, unknown_starts)
                    player.play(source, offset)
                    shutdown_candidate = None
                    pending_promo_target = None
                    current_key = key
                    current_kind = "movie"
                    current_title = str(show.get("title") or "")
                    if camera:
                        camera.set_movie(current_key, current_title, player.process)
                    current_started = time.monotonic()
                    current_offset = offset
                    duration = (source.stop - source.start if source.stop is not None
                                else runtime_seconds(show.get("runtimeMin")))
                    dashboard.started(
                        key, str(show.get("title") or ""), "movie", duration,
                        0 if source.playlist else offset,
                    )
                    state = {"key": key, "status": "playing", "offset": offset,
                             "pid": player.process.pid, "promoDelayed": promo_delayed}
                    write_state(state_path, state)
                    if promo_progress.promo_target:
                        promo_progress.set_promo(None)
                    overlay.update()
                    time.sleep(int(config["poll_seconds"]))
                    continue

            if (shutdown_candidate and not shutdown_attempted and not player.process
                    and time.monotonic() >= shutdown_check_at):
                shutdown_check_at = time.monotonic() + 30
                key, ended_monotonic = shutdown_candidate
                if time.monotonic() - ended_monotonic >= 300:
                    try:
                        power_schedule = read_power_schedule()
                        fresh = fetch_json(config["schedule_url"], int(config["schedule_timeout_seconds"]))
                        fresh.pop("generatedAt", None)
                        newest = worker.snapshot
                        same_feed = newest.schedule_json == json.dumps(fresh, sort_keys=True).encode()
                        if not same_feed or time.monotonic() - newest.schedule_at > 30:
                            allowed, reason = False, "Schedule is changing or the player feed is stale"
                        else:
                            allowed, reason = check_shutdown(fresh, key, time.time(), power_schedule)
                        if allowed and other_vlc_running():
                            allowed, reason = False, "Another VLC or observed movie process is running"
                        if allowed:
                            shutdown_attempted = True
                            shutdown_candidate = None
                            logging.warning("Shutdown preflight passed; requesting macOS shutdown")
                            request_power_off()
                        else:
                            logging.warning("Shutdown held: %s", reason)
                    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                        logging.exception("Shutdown preflight or power request failed or was not confirmed")

            target_show, _countdown_time, available_seconds, post_show = promotional_context(schedule, state, now)
            up_next = up_next_state(schedule, state, now)
            if target_show and available_seconds > 0:
                gap_key = ("post|" if post_show else "gap|") + show_key(target_show)
                promo_progress.begin_gap(gap_key)
                plan_schedule = json.dumps({k: v for k, v in schedule.items() if k != "generatedAt"},
                                           sort_keys=True).encode()
                plan_key = (gap_key, plan_schedule, frozenset(promo_progress.played),
                            available_seconds <= PROMO_START_CUTOFF_SECONDS)
                if not worker.request or worker.request.key != plan_key:
                    worker.request = PlanRequest(plan_key, plan_schedule, show_key(target_show),
                                                 now.timestamp(), available_seconds,
                                                 frozenset(promo_progress.played))
                result = worker.plan
                if result and result.key == plan_key and result.exhausted_welcome:
                    promo_progress.reset_paths(result.exhausted_welcome)
                    continue
                if result and result.key == plan_key and result.clips:
                    clip = result.clips[0]
                    target_start = parse_show_time(
                        target_show, "startTime", schedule.get("timezone") or "America/New_York"
                    )
                    valid_clip = (clip.verified_data is not None and
                                  clip.fingerprint == clip_fingerprint(clip.path))
                    remaining = target_start.timestamp() - time.time() if target_start else 0
                    if (valid_clip and remaining > 0 and
                            (clip.kind != "trailer" or remaining > PROMO_START_CUTOFF_SECONDS)):
                        promo_progress.mark_started(clip.identity)
                        promo_progress.set_promo(show_key(target_show))
                        def record_promo_pid(pid: int) -> None:
                            promo_progress.set_promo(show_key(target_show), pid)
                            latest = worker.snapshot
                            remaining_now = target_start.timestamp() - time.time()
                            if (latest.schedule_json != snapshot.schedule_json or
                                    latest.settings_json != snapshot.settings_json or
                                    time.monotonic() - latest.schedule_at > int(config["schedule_max_age_seconds"]) or
                                    (clip.kind == "trailer" and not latest.scan_complete) or
                                    (clip.kind == "trailer" and not settings_fresh(
                                        trailer_settings, time.time(), int(config["schedule_max_age_seconds"]))) or
                                    remaining_now <= 0 or
                                    (clip.kind == "trailer" and remaining_now <= PROMO_START_CUTOFF_SECONDS)):
                                raise ValueError("Promo launch cancelled because the schedule or cutoff changed")
                        player.play_clip(clip, record_promo_pid)
                        current_clip = clip
                        current_kind = clip.kind
                        current_promo_target = show_key(target_show)
                        current_started = time.monotonic()
                        dashboard.started(
                            show_key(target_show), clip.title or clip.path.stem,
                            clip.kind, clip.duration,
                        )
                        promo_label = promotion_label_for_clip(clip, schedule.get("timezone") or "America/New_York")
                        overlay.update(up_next, promo_label)
                        wait_for_promo(player.process)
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
