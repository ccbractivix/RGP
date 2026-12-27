#!/usr/bin/env python3
"""Independent theater activity log derived from player and macOS records."""

import argparse
import fcntl
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path


PLAYER_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+\s+INFO\s+(.*)$")
SYSTEM_LINE = re.compile(
    r"^(reboot|shutdown)\s+time\s+"
    r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
    r"(\d{1,2})\s+(\d\d:\d\d)\b"
)


def player_event(line):
    match = PLAYER_LINE.match(line)
    if not match:
        return None
    timestamp, message = match.groups()
    if message == "Theater player started":
        return timestamp, "Player service started"
    if message == "Shutdown requested":
        return timestamp, "Player service stopping (reason not verified)"
    if message.startswith("Starting VLC playlist: "):
        return timestamp, "Movie playlist launch requested: " + Path(message.split(": ", 1)[1]).name
    movie = re.match(r"^Starting VLC at \d+ seconds: (.+)$", message)
    if movie:
        return timestamp, "Movie launch requested: " + Path(movie.group(1)).name
    clip = re.match(r"^Starting (trailer|trailers|welcome|welcome clips) clip: (.+)$",
                    message, re.IGNORECASE)
    if clip:
        kind = "Trailer" if clip.group(1).lower().startswith("trailer") else "Welcome"
        return timestamp, kind + " clip launch requested: " + Path(clip.group(2)).name
    return None


def system_events(output, now, first_day):
    events = []
    for line in output.splitlines():
        match = SYSTEM_LINE.match(line)
        if not match:
            continue
        kind, month, day, clock = match.groups()
        for year in (now.year, now.year - 1):
            try:
                stamp = datetime.strptime(f"{year} {month} {day} {clock}", "%Y %b %d %H:%M")
            except ValueError:
                continue
            if stamp <= now + timedelta(minutes=1):
                break
        else:
            continue
        if stamp.date().isoformat() < first_day:
            continue
        minute = stamp.strftime("%Y-%m-%d %H:%M")
        description = "Mac started (system record)" if kind == "reboot" else "Mac shutdown (system record)"
        events.append((f"system:{kind}:{minute}", minute + ":00", description))
    return events


class ActivityLog:
    def __init__(self, directory, source, now=None):
        self.directory = directory
        self.source = source
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(directory / "activity.sqlite3")
        self.db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events "
            "(id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, description TEXT NOT NULL)"
        )
        self.db.execute("INSERT OR IGNORE INTO state VALUES ('first_day', ?)",
                        ((now or datetime.now()).date().isoformat(),))
        self.db.commit()
        self.first_day = self.get_state("first_day")
        self.dirty = {row[0] for row in self.db.execute("SELECT DISTINCT substr(timestamp, 1, 10) FROM events")}

    def get_state(self, key):
        row = self.db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def put_state(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, str(value)))

    def add(self, event_id, timestamp, description):
        if timestamp[:10] >= self.first_day:
            cursor = self.db.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?)",
                                     (event_id, timestamp, description))
            if cursor.rowcount:
                self.dirty.add(timestamp[:10])

    def read_player(self):
        with self.source.open("rb") as source:
            info = os.fstat(source.fileno())
            identity = f"{info.st_dev}:{info.st_ino}"
            offset = int(self.get_state("offset") or 0)
            generation = int(self.get_state("generation") or 0)
            if self.get_state("source") != identity or info.st_size < offset:
                offset = 0
                generation += 1
            source.seek(offset)
            with self.db:
                while True:
                    start = source.tell()
                    line = source.readline()
                    if not line or not line.endswith(b"\n"):
                        source.seek(start)
                        break
                    event = player_event(line.decode("utf-8", errors="replace").rstrip("\r\n"))
                    if event:
                        self.add(f"player:{identity}:{generation}:{start}", *event)
                self.put_state("source", identity)
                self.put_state("offset", source.tell())
                self.put_state("generation", generation)

    def read_system(self, now=None):
        now = now or datetime.now()
        boot = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.boottime"], check=True,
                              capture_output=True, text=True, timeout=10).stdout
        match = re.search(r"\bsec\s*=\s*(\d+)", boot)
        if not match:
            raise ValueError("Cannot parse Mac boot time")
        started = datetime.fromtimestamp(int(match.group(1)))
        with self.db:
            minute = started.strftime("%Y-%m-%d %H:%M")
            self.add(f"system:reboot:{minute}", started.strftime("%Y-%m-%d %H:%M:%S"),
                     "Mac started (system boot time)")
        last = subprocess.run(["/usr/bin/last", "-1000"], check=True,
                              capture_output=True, text=True, timeout=10).stdout
        with self.db:
            for event in system_events(last, now, self.first_day):
                self.add(*event)

    def write_reports(self):
        for day in sorted(self.dirty):
            rows = self.db.execute(
                "SELECT timestamp, description FROM events WHERE substr(timestamp, 1, 10) = ? "
                "ORDER BY timestamp, id", (day,)
            )
            path = self.directory / f"{day}.txt"
            temporary = self.directory / f".{day}.tmp"
            with temporary.open("w", encoding="utf-8") as report:
                report.write(f"Theater activity — {day} (Mac local time)\n")
                report.write("Launch requests do not confirm picture or sound. "
                             "Mac shutdown records may appear after the next startup.\n\n")
                for timestamp, description in rows:
                    report.write(f"{timestamp[11:]}  {description}\n")
                report.flush()
                os.fsync(report.fileno())
            os.replace(temporary, path)
            self.dirty.remove(day)

    def close(self):
        self.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path.home() / "TheaterPlayer/logs/launchd.out.log")
    parser.add_argument("--directory", type=Path, default=Path.home() / "Documents/TheaterActivity")
    parser.add_argument("--once", action="store_true", help="Collect once and exit")
    args = parser.parse_args()
    os.umask(0o077)
    args.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.directory / "activity.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Activity logger is already running", file=sys.stderr)
            return 1
        logger = ActivityLog(args.directory, args.source)
        next_system = 0.0
        try:
            while True:
                errors = []
                try:
                    logger.read_player()
                except (OSError, ValueError, sqlite3.Error) as error:
                    errors.append(f"Player log unavailable: {error}")
                if time.monotonic() >= next_system:
                    try:
                        logger.read_system()
                    except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error) as error:
                        errors.append(f"Mac activity unavailable: {error}")
                    next_system = time.monotonic() + 60
                try:
                    logger.write_reports()
                except (OSError, sqlite3.Error) as error:
                    errors.append(f"Activity report unavailable: {error}")
                for error in errors:
                    print(error, file=sys.stderr, flush=True)
                if args.once:
                    return 1 if errors else 0
                time.sleep(5)
        finally:
            logger.close()


if __name__ == "__main__":
    raise SystemExit(main())
