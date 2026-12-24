#!/usr/bin/env python3
"""Run one temporary trailer-to-movie test without changing the live player."""

import argparse
import http.server
import json
import math
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

import theater_player as player
from theater_player import clip_identity


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def live_snapshot(config, trailer, start):
    schedule = player.fetch_json(config["schedule_url"], 15)
    if (schedule.get("timezone") or "America/New_York") != "America/New_York":
        raise ValueError("The live schedule timezone differs from the test timezone")
    request = Request(
        "https://theater-backend-qf1b.onrender.com/api/player/trailer-settings",
        headers={"Authorization": "Bearer " + config["player_sync_token"]},
    )
    with build_opener(NoRedirect).open(request, timeout=15) as response:
        settings = json.load(response)
    settings["cachedAt"] = time.time()
    if not player.settings_fresh(settings, time.time(), 300):
        raise ValueError("Invalid live trailer settings")
    now = datetime.now(ZoneInfo(schedule.get("timezone") or "America/New_York"))
    upcoming = [(when, show) for when, _, show in player.schedule_entries(schedule)
                if when.timestamp() > now.timestamp()]
    if not upcoming:
        raise ValueError("No upcoming real movie showing was found")
    target = dict(upcoming[0][1])
    target["date"] = start.strftime("%Y-%m-%d")
    target["startTime"] = start.strftime("%H:%M:%S")
    target["title"] = "TEST: " + str(target.get("title") or "")
    schedule["shows"].append(target)
    player.apply_trailer_settings(schedule, settings, time.time(), 300)
    if type(target.get("kidFriendlyTrailersOnly")) is not bool:
        raise ValueError("The test target has no valid trailer restriction setting")
    identity = clip_identity(trailer)
    approval = next((clip for clip in settings["clips"] if clip.get("clipId") == identity), None)
    if not approval or approval.get("state") != "available" or approval.get("disabled") is not False:
        raise ValueError("The selected trailer is not enabled and available in live settings")
    if target["kidFriendlyTrailersOnly"] and approval.get("childApproved") is not True:
        raise ValueError("The selected trailer is not approved for the restricted test movie")
    match = player.IMDB_RE.search(trailer.name)
    if not match or not any(
        player.base_movie_id(show.get("libraryId")) == match.group(0).lower()
        for show in player.promotion_targets(schedule, target, now)
    ):
        raise ValueError("The selected trailer is not eligible for this simulated showing")
    return schedule, settings, target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trailer", type=Path, required=True)
    parser.add_argument("--movie", type=Path, required=True)
    parser.add_argument("--display", required=True)
    parser.add_argument("--welcome", action="store_true",
                        help="use the supplied video as a stand-in welcome clip")
    parser.add_argument("--simulate-overrun", action="store_true",
                        help="simulate an underestimated trailer duration so it runs past showtime")
    parser.add_argument("--live-snapshot", action="store_true",
                        help="read real schedule and approval settings; use a local simulated showtime")
    args = parser.parse_args()
    if args.live_snapshot and (args.welcome or args.simulate_overrun):
        parser.error("--live-snapshot cannot be combined with --welcome or --simulate-overrun")
    app = Path(__file__).resolve().parent
    config = json.loads((Path.home() / "TheaterPlayer/config.json").read_text())
    vlc = config["vlc_executable"]
    if not args.trailer.is_file() or not args.movie.is_file():
        raise ValueError("The test trailer and movie must both exist")
    if args.trailer.suffix.lower() not in (".mp4", ".m4v", ".mov"):
        raise ValueError("Test trailer must be an MP4, M4V, or MOV file")
    if subprocess.run(["pgrep", "-if", "VLC.app/Contents/MacOS/VLC"],
                      capture_output=True, check=False).returncode == 0:
        raise RuntimeError("VLC is already running; test cancelled")
    duration = float(subprocess.check_output([str(app / "media-duration"), str(args.trailer)], text=True))
    if not math.isfinite(duration) or not 1 <= duration <= 240:
        raise ValueError("Test trailer must be between 1 and 240 seconds")
    if args.simulate_overrun and duration < 110:
        raise ValueError("The overrun test requires a trailer at least 110 seconds long")
    if args.trailer.stat().st_size > 1024 * 1024 * 1024:
        raise ValueError("Test trailer exceeds the 1 GiB limit")

    with tempfile.TemporaryDirectory(prefix="theater-transition-test-") as directory:
        root = Path(directory)
        movies = root / "Movies"
        trailers = movies / "Trailers"
        welcome = movies / "Welcome Clips"
        trailers.mkdir(parents=True)
        welcome.mkdir()
        clip = (trailers / args.trailer.name if args.live_snapshot else
                welcome / f"Test Welcome{args.trailer.suffix}" if args.welcome
                else trailers / f"[tt9999998] Test Trailer{args.trailer.suffix}")
        shutil.copy2(args.trailer, clip)
        identity = clip_identity(clip)
        tz = ZoneInfo("America/New_York")
        if args.simulate_overrun:
            wait_seconds = 90
        elif args.live_snapshot:
            wait_seconds = max(math.ceil(duration) + 65, 100)
        else:
            wait_seconds = max(math.ceil(duration) + 35, 70)
        start = datetime.fromtimestamp(time.time() + wait_seconds, tz).replace(microsecond=0)
        promoted = start + timedelta(hours=1)

        def show(when, library_id, title):
            return {"date": when.strftime("%Y-%m-%d"), "startTime": when.strftime("%H:%M:%S"),
                    "runtimeMin": 120, "libraryId": library_id, "title": title,
                    "blockedByClosure": False}

        schedule = {"timezone": "America/New_York", "shows": [
            show(start, "tt9999999", "Transition Test Movie"),
            show(promoted, "tt9999998", "GOAT Trailer Test"),
        ]}
        settings = {
            "titles": [{"id": "tt9999999", "kidFriendlyTrailersOnly": True}],
            "clips": [{"clipId": identity, "state": "available", "disabled": False,
                       "childApproved": True}],
            "mainFeatures": [],
        }
        movie_id = "tt9999999"
        if args.live_snapshot:
            schedule, settings, target = live_snapshot(config, clip, start)
            movie_id = player.base_movie_id(target["libraryId"])
            print(f"Using live settings and schedule snapshot for simulated showing: {target['title']}",
                  flush=True)
        (movies / f"[{movie_id}] Test Movie{args.movie.suffix}").symlink_to(args.movie.resolve())

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _format, *unused):
                pass

            def reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(schedule if self.path == "/schedule" else settings)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.reply({"ok": True})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        duration_helper = app / "media-duration"
        if args.simulate_overrun:
            duration_helper = root / "simulated-duration"
            duration_helper.write_text("#!/bin/sh\nprintf '60\\n'\n")
            duration_helper.chmod(0o700)
        test_config = {
            "movie_folder": str(movies), "vlc_executable": vlc,
            "schedule_url": base + "/schedule", "trailer_settings_url": base + "/settings",
            "trailer_inventory_url": base + "/inventory", "player_sync_token": "local-test",
            "poll_seconds": 1, "schedule_timeout_seconds": 5, "fullscreen": False,
            "overlay_display_name": args.display, "playback_overlay_executable": str(app / "playback-overlay"),
            "media_duration_executable": str(duration_helper),
        }
        config_path = root / "config.json"
        config_path.write_text(json.dumps(test_config))
        if subprocess.run(["pgrep", "-if", "VLC.app/Contents/MacOS/VLC"],
                          capture_output=True, check=False).returncode == 0:
            server.shutdown()
            server.server_close()
            server_thread.join()
            raise RuntimeError("VLC started while preparing the test; test cancelled")
        print(f"Simulated showtime: {start.strftime('%I:%M:%S %p')}. The test stops after the movie starts.",
              flush=True)
        if args.simulate_overrun:
            print("Simulating an underestimated clip duration; the clip should finish after showtime.",
                  flush=True)
        movie_started = threading.Event()
        clip_started = threading.Event()
        process = None
        try:
            process = subprocess.Popen(
                [sys.executable, "-u", str(app / "theater_player.py"), "--config", str(config_path)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )

            def read_output():
                for line in process.stdout:
                    print(line, end="", flush=True)
                    if ("Starting welcome clip:" if args.welcome else "Starting trailer clip:") in line:
                        clip_started.set()
                    if "Starting VLC at " in line:
                        movie_started.set()

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            deadline = time.monotonic() + max(wait_seconds + 50, duration + 85, 120)
            while not movie_started.wait(0.25):
                if process.poll() is not None:
                    raise RuntimeError(f"Test player exited unexpectedly: {process.returncode}")
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timed out waiting for the test movie")
            if not clip_started.is_set():
                raise RuntimeError("Movie started without the test clip")
            if args.simulate_overrun and time.time() <= start.timestamp():
                raise RuntimeError("Movie started before the simulated showtime")
            print("Test movie started; stopping the isolated test in 10 seconds.", flush=True)
            time.sleep(10)
        finally:
            try:
                if process and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        raise RuntimeError("Test player did not stop cleanly; check for an orphaned VLC process")
            finally:
                server.shutdown()
                server.server_close()
                server_thread.join()
        print("Isolated transition test stopped.", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Test failed: {error}", file=sys.stderr)
        raise SystemExit(1)
