"""Scheduled, isolated camera snapshot worker."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo


SNAPSHOT_NAME = re.compile(r"^snapshot_(\d{8}T\d{6})_([+-]\d{4})\.jpg$")
MAX_IMAGE_BYTES = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def slot_for(timestamp: float, timezone: str) -> datetime | None:
    local = datetime.fromtimestamp(timestamp, ZoneInfo(timezone))
    if local.minute % 15 != 5 or local.second > 15:
        return None
    return local.replace(second=0, microsecond=0)


def prune_snapshots(folder: Path, now: float) -> None:
    cutoff = now - 90 * 86400
    if not folder.exists():
        return
    for path in folder.iterdir():
        match = SNAPSHOT_NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            captured = datetime.strptime("".join(match.groups()), "%Y%m%dT%H%M%S%z").timestamp()
        except ValueError:
            logging.warning("Ignoring invalid snapshot filename: %s", path.name)
            continue
        if captured < cutoff:
            try:
                path.unlink()
            except OSError:
                logging.exception("Could not remove expired camera snapshot: %s", path)


def latest_snapshot(folder: Path) -> str | None:
    if not folder.exists():
        return None
    latest = None
    for path in folder.iterdir():
        match = SNAPSHOT_NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            captured = datetime.strptime("".join(match.groups()), "%Y%m%dT%H%M%S%z").timestamp()
        except ValueError:
            continue
        if latest is None or captured > latest[0]:
            latest = (captured, str(path))
    return latest[1] if latest else None


def clean_staging(folder: Path, now: float) -> None:
    if not folder.exists():
        return
    for path in folder.glob(".camera-stage-*"):
        if not re.fullmatch(r"\.camera-stage-[a-z0-9_]{8}", path.name):
            continue
        if path.is_symlink() or not path.is_dir() or now - path.stat().st_mtime < 86400:
            continue
        image = path / "frame.jpg"
        if image.is_symlink():
            continue
        image.unlink(missing_ok=True)
        try:
            path.rmdir()
        except OSError:
            logging.warning("Could not remove camera staging directory: %s", path)


class CameraSnapshots:
    def __init__(self, config: dict, capture=None, upload=None) -> None:
        self.config = config
        self.folder = Path(config["camera_snapshot_folder"]).expanduser()
        self.capture = capture or self._capture
        self.upload = upload or self._upload
        self.lock = threading.Lock()
        self.child_lock = threading.Lock()
        self.child = None
        self.active = None
        self.generation = 0
        self.latest_path = None
        self.stop_event = threading.Event()
        self.last_slot = None
        self.last_cleanup = 0.0
        self.thread = threading.Thread(target=self._run, name="theater-camera", daemon=True)
        self.thread.start()

    def set_movie(self, key: str | None, title: str = "", process=None) -> None:
        with self.lock:
            identity = (key, title, process) if key and process else None
            if identity != self.active:
                self.generation += 1
                self.active = identity

    def _active_snapshot(self):
        with self.lock:
            return self.active, self.generation

    def _still_playing(self, active, generation) -> bool:
        with self.lock:
            return (not self.stop_event.is_set() and active is not None
                    and self.active == active and self.generation == generation
                    and active[2].poll() is None)

    def _run(self) -> None:
        try:
            prune_snapshots(self.folder, time.time())
            clean_staging(self.folder, time.time())
            latest = latest_snapshot(self.folder)
            with self.lock:
                self.latest_path = latest
        except OSError:
            logging.exception("Could not inspect camera snapshot folder")
        while not self.stop_event.is_set():
            try:
                self._tick(time.time())
            except (OSError, ValueError, subprocess.SubprocessError, URLError):
                logging.exception("Camera snapshot operation failed")
            self.stop_event.wait(1)

    def _tick(self, now: float) -> None:
        if now - self.last_cleanup >= 3600 or now < self.last_cleanup:
            prune_snapshots(self.folder, now)
            clean_staging(self.folder, now)
            latest = latest_snapshot(self.folder)
            with self.lock:
                self.latest_path = latest
            self.last_cleanup = now
        slot = slot_for(now, self.config["camera_timezone"])
        if slot is None:
            return
        slot_key = (slot.strftime("%Y%m%dT%H%M%S%z"), slot.fold)
        if slot_key == self.last_slot:
            return
        self.last_slot = slot_key
        active, generation = self._active_snapshot()
        if not self._still_playing(active, generation):
            return
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = slot.strftime("snapshot_%Y%m%dT%H%M%S_%z.jpg")
        destination = self.folder / name
        if destination.exists():
            logging.warning("Camera snapshot slot already exists: %s", name)
            return
        staging = Path(tempfile.mkdtemp(prefix=".camera-stage-", dir=self.folder))
        temporary = staging / "frame.jpg"
        try:
            self.capture(temporary, active[1], self.config["camera_timezone"])
            if not self._still_playing(active, generation):
                logging.warning("Movie changed during camera capture; snapshot discarded")
                return
            info = temporary.lstat()
            if temporary.is_symlink() or not temporary.is_file() or not 0 < info.st_size <= MAX_IMAGE_BYTES:
                raise ValueError("Camera produced an invalid or oversized image")
            os.chmod(temporary, 0o600)
            os.link(temporary, destination, follow_symlinks=False)
            temporary.unlink()
            with self.lock:
                self.latest_path = str(destination)
            logging.info("Saved camera snapshot: %s", destination)
            if self.config.get("camera_upload_url"):
                self.upload(destination, slot)
        finally:
            temporary.unlink(missing_ok=True)
            staging.rmdir()

    def _capture(self, destination: Path, title: str, timezone: str) -> None:
        process = subprocess.Popen(
            [self.config["camera_capture_executable"], str(destination), title, timezone],
            stdout=subprocess.DEVNULL,
        )
        with self.child_lock:
            self.child = process
            if self.stop_event.is_set():
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
        try:
            try:
                status = process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
            if status:
                raise subprocess.CalledProcessError(status, process.args)
        finally:
            with self.child_lock:
                self.child = None

    def _upload(self, path: Path, slot: datetime) -> None:
        image = path.read_bytes()
        request = Request(self.config["camera_upload_url"], data=image, method="PUT", headers={
            "Authorization": f"Bearer {self.config['player_sync_token']}",
            "Content-Type": "image/jpeg",
            "X-Capture-Slot": slot.isoformat(),
        })
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            if response.status not in (200, 201, 204):
                raise OSError(f"Camera upload returned HTTP {response.status}")

    def close(self) -> None:
        self.stop_event.set()
        with self.child_lock:
            if self.child is not None and self.child.poll() is None:
                try:
                    self.child.terminate()
                except ProcessLookupError:
                    pass
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            logging.warning("Camera worker is still finishing; player shutdown will continue")

    def latest(self) -> str | None:
        with self.lock:
            return self.latest_path
