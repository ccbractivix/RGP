"""Local, asynchronous control-room status; never controls movie playback."""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class PlaybackHistory:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.shows: dict[str, dict] = {}
        self.current: dict | None = None
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved.get("version") != 1 or not isinstance(saved.get("shows"), dict):
                raise ValueError("Invalid control-room playback history")
            self.shows = saved["shows"]
            for record in self.shows.values():
                if record.get("status") in ("playing", "completed"):
                    record["status"] = "review"
                    record["reason"] = "Previous playback was not verified."

    def started(self, details: dict) -> None:
        self.current = dict(details)
        if details["kind"] == "movie":
            key = details["key"]
            previous = self.shows.get(key, {})
            self.shows[key] = {
                **details, "status": "playing",
                "firstStartedAt": previous.get("firstStartedAt", details["startedAt"]),
            }

    def ended(self, result: int | None, elapsed: float, reason: str | None) -> None:
        current, self.current = self.current, None
        if not current or current["kind"] != "movie":
            return
        record = self.shows[current["key"]]
        record.update({
            "status": "review",
            "endedAt": time.time(),
            "reason": reason or "VLC exited; normal completion cannot be verified.",
        })

    def save(self) -> None:
        cutoff = time.time() - 30 * 24 * 3600
        self.shows = {key: record for key, record in self.shows.items()
                      if record.get("startedAt", 0) >= cutoff}
        atomic_json(self.path, {"version": 1, "shows": self.shows})

    def snapshot(self, schedule: dict, schedule_updated_at: float | None,
                 player_status: str, now: float, feed: dict | None = None,
                 feed_updated_at: float | None = None, feed_stale: bool = True) -> dict:
        timezone = schedule.get("timezone") or "America/New_York"
        today = datetime.fromtimestamp(now, ZoneInfo(timezone)).date().isoformat()
        complete_schedule = bool(feed and feed.get("date") == today)
        entries = feed["entries"] if complete_schedule else schedule.get("shows", [])
        rows = []
        for show in entries:
            date = show.get("startDate") if complete_schedule else show.get("date")
            if date != today:
                continue
            key = f"|{date}|{show.get('startTime')}|{show.get('libraryId')}"
            history = self.shows.get(key, {})
            rows.append({
                "key": key, "title": str(show.get("title") or ""),
                "startTime": str(show.get("startTime") or ""),
                "durationSeconds": runtime_seconds(show.get("runtimeMin")),
                "type": str(show.get("type") or "movie"),
                "blocked": bool(feed.get("closure")) if complete_schedule else bool(show.get("blockedByClosure")),
                "status": history.get("status", "scheduled"),
                "reason": history.get("reason"),
            })
        rows.sort(key=lambda row: (row["startTime"], row["title"]))
        return {
            "version": 1, "updatedAt": now, "date": today, "timezone": timezone,
            "scheduleUpdatedAt": feed_updated_at if complete_schedule else schedule_updated_at,
            "scheduleStale": (feed_stale or feed_updated_at is None or now - feed_updated_at > 75)
            if complete_schedule else True,
            "playerStatus": player_status,
            "scheduleScope": "all" if complete_schedule else "movies_only",
            "current": self.current, "entries": rows,
        }


def runtime_seconds(minutes: Any) -> float | None:
    try:
        value = float(minutes) * 60
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


class ControlRoom:
    def __init__(self, config: dict) -> None:
        self.enabled = bool(config.get("control_room_enabled"))
        self.config = config
        self.events: queue.Queue = queue.Queue(maxsize=1000)
        self.latest: tuple | None = None
        self.feed: tuple = (None, None, True)
        self.latest_camera = None
        self.stop_event = threading.Event()
        self.fetch_thread = None
        self.last_publish = 0.0
        self.thread = None
        if self.enabled:
            self.thread = threading.Thread(target=self._run, name="theater-control-room", daemon=True)
            self.thread.start()
            self.fetch_thread = threading.Thread(target=self._fetch, name="theater-control-feed", daemon=True)
            self.fetch_thread.start()

    def _enqueue(self, event: tuple) -> None:
        if self.thread and self.thread.is_alive():
            try:
                self.events.put_nowait(event)
            except queue.Full:
                logging.error("Control-room event queue full; status and history may be incomplete")

    def started(self, key: str, title: str, kind: str, duration: float | None,
                offset: float = 0) -> None:
        if self.enabled:
            now = time.time()
            remaining = max(0, duration - offset) if duration is not None else None
            self._enqueue(("started", {
                "key": key, "title": title, "kind": kind, "durationSeconds": duration,
                "startedAt": now, "offsetSeconds": offset, "remainingSeconds": remaining,
                "expectedEndAt": now + remaining if remaining is not None else None,
            }))

    def ended(self, result: int | None, elapsed: float, reason: str | None = None) -> None:
        if self.enabled:
            self._enqueue(("ended", (result, elapsed, reason)))

    def publish(self, schedule: dict | None, schedule_updated_at: float | None,
                status: str, latest_camera: str | None = None) -> None:
        if self.enabled:
            self.latest = (schedule or {}, schedule_updated_at, status)
            self.latest_camera = latest_camera
            if time.monotonic() - self.last_publish >= 1:
                self.last_publish = time.monotonic()
                self._enqueue(("refresh", None))

    def close(self) -> None:
        if self.thread:
            self.stop_event.set()
            self._enqueue(("stop", None))
            self.thread.join(timeout=3)
            if self.thread.is_alive():
                logging.error("Control-room writer did not stop within 3 seconds")

    def _fetch(self) -> None:
        while not self.stop_event.is_set():
            self._fetch_once()
            self.stop_event.wait(60)

    def _fetch_once(self) -> None:
        try:
            request = Request(self.config["control_room_url"],
                              headers={"Authorization": f"Bearer {self.config['player_sync_token']}"})
            with urlopen(request, timeout=int(self.config["schedule_timeout_seconds"])) as response:
                feed = json.load(response)
            if (not isinstance(feed, dict) or not isinstance(feed.get("entries"), list)
                    or not all(isinstance(entry, dict)
                               and all(isinstance(entry.get(field), str)
                                       for field in ("startDate", "startTime", "title", "type"))
                               for entry in feed["entries"])
                    or not isinstance(feed.get("date"), str)
                    or not isinstance(feed.get("previousDay"), dict)
                    or not isinstance(feed.get("timezone"), str)
                    or "closure" not in feed
                    or (feed["closure"] is not None and not isinstance(feed["closure"], dict))):
                raise ValueError("Invalid control-room feed")
            ZoneInfo(feed["timezone"])
            self.feed = (feed, time.time(), False)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logging.warning("Control-room feed unavailable: %s", exc)
            self.feed = (self.feed[0], self.feed[1], True)

    def _run(self) -> None:
        viewer = None
        try:
            history = PlaybackHistory(Path(self.config["control_room_history_file"]).expanduser())
            error = None
            while True:
                event, value = self.events.get()
                if event == "started":
                    history.started(value)
                elif event == "ended":
                    history.ended(*value)
                elif event == "stop":
                    history.ended(None, 0, "Player stopped; showing was interrupted.")
                if event != "refresh":
                    try:
                        history.save()
                        error = None
                    except OSError as exc:
                        error = "Playback history could not be saved; completion is not reliable."
                        logging.error("%s %s", error, exc)
                schedule, refreshed, status = self.latest or ({}, None, "starting")
                state = history.snapshot(schedule, refreshed, "stopped" if event == "stop" else status,
                                         time.time(), *self.feed)
                state["error"] = error
                state["cameraEnabled"] = bool(self.config.get("camera_enabled"))
                state["latestCameraPath"] = self.latest_camera
                atomic_json(Path(self.config["control_room_state_file"]).expanduser(), state)
                if event == "stop":
                    return
                if viewer is None or viewer.poll() is not None:
                    executable = Path(self.config["control_room_executable"]).expanduser()
                    display = self.config.get("control_room_display_name")
                    if not display:
                        raise ValueError("control_room_display_name must name the control-room display")
                    viewer = subprocess.Popen([
                        str(executable), "--state-file", self.config["control_room_state_file"], display,
                    ])
        except (OSError, ValueError, TypeError, KeyError):
            logging.exception("Control-room dashboard unavailable; playback continues independently")
        finally:
            if viewer and viewer.poll() is None:
                viewer.terminate()
                try:
                    viewer.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    viewer.kill()
                    viewer.wait()
