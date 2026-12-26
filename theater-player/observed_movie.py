#!/usr/bin/env python3
"""Experimental movie observer: 0 verified end, 2 stopped, 3 uncertain end, 1 error."""

import argparse
import ctypes
import math
import queue
import signal
import sys
import time
from pathlib import Path

from completion_observer import CompletionObserver


LIBRARY = "/Applications/VLC.app/Contents/MacOS/lib/libvlc.dylib"
EVENTS = {0x104: "playing", 0x105: "paused", 0x106: "stopped", 0x109: "end", 0x10A: "error"}
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)


def nonnegative(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("time must be finite and nonnegative")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path)
    parser.add_argument("--start", type=nonnegative, default=0)
    parser.add_argument("--stop", type=nonnegative)
    parser.add_argument("--fullscreen", action="store_true")
    args = parser.parse_args()
    if args.stop is not None and args.stop <= args.start:
        parser.error("stop must be after start")
    media_path = args.media.expanduser().resolve(strict=True)
    if not media_path.is_file() or media_path.suffix.lower() not in (".mp4", ".m4v", ".mov", ".mkv"):
        parser.error("media must be a supported local movie file")

    vlc = ctypes.CDLL(LIBRARY)

    def bind(name, result, *parameters):
        function = getattr(vlc, name)
        function.restype = result
        function.argtypes = list(parameters)
        return function

    ptr = ctypes.c_void_p
    new = bind("libvlc_new", ptr, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p))
    release = bind("libvlc_release", None, ptr)
    media_new = bind("libvlc_media_new_path", ptr, ptr, ctypes.c_char_p)
    media_option = bind("libvlc_media_add_option", None, ptr, ctypes.c_char_p)
    media_release = bind("libvlc_media_release", None, ptr)
    player_new = bind("libvlc_media_player_new_from_media", ptr, ptr)
    player_release = bind("libvlc_media_player_release", None, ptr)
    manager_for = bind("libvlc_media_player_event_manager", ptr, ptr)
    attach = bind("libvlc_event_attach", ctypes.c_int, ptr, ctypes.c_int, CALLBACK, ptr)
    detach = bind("libvlc_event_detach", None, ptr, ctypes.c_int, CALLBACK, ptr)
    play = bind("libvlc_media_player_play", ctypes.c_int, ptr)
    stop = bind("libvlc_media_player_stop", None, ptr)
    position = bind("libvlc_media_player_get_time", ctypes.c_int64, ptr)
    length = bind("libvlc_media_player_get_length", ctypes.c_int64, ptr)
    option_values = [b"--no-video-title-show", b"--audio-language=en"]
    if args.fullscreen:
        option_values.insert(0, b"--fullscreen")
    options = (ctypes.c_char_p * len(option_values))(*option_values)
    instance = new(len(options), options)
    if not instance:
        raise RuntimeError("Could not initialize LibVLC")
    player = manager = None
    callbacks = {}
    requested_stop = False

    def request_stop(_signum, _frame):
        nonlocal requested_stop
        requested_stop = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    try:
        media = media_new(instance, str(media_path).encode())
        if not media:
            raise RuntimeError("Could not create media")
        try:
            if args.start:
                media_option(media, f":start-time={args.start}".encode())
            if args.stop is not None:
                media_option(media, f":stop-time={args.stop}".encode())
            player = player_new(media)
        finally:
            media_release(media)
        if not player:
            raise RuntimeError("Could not create media player")
        manager = manager_for(player)
        if not manager:
            raise RuntimeError("Could not obtain event manager")
        events = queue.Queue()
        for code, name in EVENTS.items():
            def receive(_event, _context, event=name):
                events.put(event)
            callback = CALLBACK(receive)
            if attach(manager, code, callback, None):
                raise RuntimeError(f"Could not subscribe to {name}")
            callbacks[code] = callback
        observer = CompletionObserver()
        if play(player):
            raise RuntimeError("LibVLC refused to start playback")
        startup_deadline = time.monotonic() + 60
        end_deadline = None
        saw_end = False
        started_at = None
        last_position = args.start
        last_sample_at = None
        media_length = None
        while True:
            if requested_stop:
                observer.observe("interrupted")
                break
            now = time.monotonic()
            if not observer.started and now >= startup_deadline:
                raise RuntimeError("Timed out waiting for playback to start")
            if end_deadline is not None and now >= end_deadline:
                break
            if started_at is not None:
                duration = length(player)
                if duration > 0:
                    media_length = duration / 1000
                position_ms = position(player)
                if position_ms >= 0:
                    current_position = position_ms / 1000
                    if current_position >= args.start - 3:
                        if (last_sample_at is not None
                                and (current_position - last_position > now - last_sample_at + 3
                                     or last_position - current_position > 3)):
                            observer.observe("interrupted")
                            print("Playback position jumped; completion requires review", flush=True)
                        last_position = current_position
                        last_sample_at = now
            try:
                event = events.get(timeout=0.1)
            except queue.Empty:
                continue
            print(f"LibVLC observed: {event}", flush=True)
            if event == "paused":
                observer.observe("interrupted")
            else:
                observer.observe(event)
            if event == "playing" and started_at is None:
                started_at = time.monotonic()
                last_sample_at = started_at
            if event == "end":
                saw_end = True
                expected_end = min(media_length, args.stop) if media_length and args.stop is not None else media_length
                if (expected_end is None or expected_end <= args.start or started_at is None
                        or time.monotonic() - started_at < max(0, expected_end - args.start - 3)):
                    observer.observe("interrupted")
                    print("Movie duration or playback time could not confirm the end", flush=True)
                end_deadline = time.monotonic() + 1
            elif event == "error":
                break
            elif event == "stopped" and not saw_end:
                break
        if requested_stop:
            observer.observe("interrupted")
        verified = observer.completion_verified()
        print(f"LibVLC end observed: {verified}", flush=True)
        if verified:
            return 0
        if observer.error:
            return 1
        if requested_stop or not saw_end:
            return 2
        return 3
    finally:
        if player:
            stop(player)
            for code, callback in callbacks.items():
                detach(manager, code, callback, None)
            player_release(player)
        release(instance)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError):
        import traceback
        traceback.print_exc()
        sys.exit(1)
