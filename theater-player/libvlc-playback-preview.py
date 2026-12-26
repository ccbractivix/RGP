#!/usr/bin/env python3
"""Experimental standalone LibVLC video preview. Never shuts down the Mac."""

import argparse
import ctypes
import math
import queue
import signal
import time
from pathlib import Path

from completion_observer import CompletionObserver


LIBRARY = "/Applications/VLC.app/Contents/MacOS/lib/libvlc.dylib"
EVENTS = {0x104: "playing", 0x106: "stopped", 0x109: "end", 0x10A: "error"}
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)


def nonnegative_number(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a finite nonnegative number")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path)
    parser.add_argument("--start", type=nonnegative_number, default=0)
    parser.add_argument("--stop", type=nonnegative_number, required=True)
    parser.add_argument("--interrupt-after", type=nonnegative_number)
    parser.add_argument("--fullscreen", action="store_true")
    args = parser.parse_args()
    if args.stop <= args.start:
        parser.error("--stop must be greater than --start")
    if args.stop - args.start > 60:
        parser.error("this experimental preview is limited to 60 seconds")
    media_path = args.media.expanduser().resolve(strict=True)
    if not media_path.is_file() or media_path.suffix.lower() not in (".mp4", ".m4v", ".mov", ".mkv"):
        parser.error("media must be a local movie file, not a playlist")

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
    if args.fullscreen:
        options = (ctypes.c_char_p * 3)(b"--fullscreen", b"--no-video-title-show", b"--audio-language=en")
    else:
        options = (ctypes.c_char_p * 2)(b"--no-video-title-show", b"--audio-language=en")
    instance = new(len(options), options)
    if not instance:
        raise RuntimeError("Could not initialize LibVLC")
    player = None
    callbacks = {}
    manager = None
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
            media_option(media, f":start-time={args.start}".encode())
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
        deadline = time.monotonic() + (args.stop - args.start) + 60
        interrupt_at = None
        end_deadline = None
        while time.monotonic() < deadline:
            if requested_stop or (interrupt_at is not None and time.monotonic() >= interrupt_at):
                observer.observe("interrupted")
                stop(player)
                print("Observed: interrupted", flush=True)
                break
            if end_deadline is not None and time.monotonic() >= end_deadline:
                break
            try:
                event = events.get(timeout=0.1)
            except queue.Empty:
                continue
            observer.observe(event)
            print(f"Observed: {event}", flush=True)
            if event == "playing" and args.interrupt_after is not None and interrupt_at is None:
                interrupt_at = time.monotonic() + args.interrupt_after
            if event == "end":
                end_deadline = time.monotonic() + 1
            elif event in ("error", "stopped"):
                break
        else:
            raise RuntimeError("Timed out waiting for playback")
        if requested_stop:
            observer.observe("interrupted")
        print("Observed natural end:", observer.completion_verified(), flush=True)
        print("Experimental observation only; no shutdown is performed.", flush=True)
        return 0 if observer.completion_verified() or observer.interrupted else 1
    finally:
        if player:
            stop(player)
            for code, callback in callbacks.items():
                detach(manager, code, callback, None)
            player_release(player)
        release(instance)


if __name__ == "__main__":
    raise SystemExit(main())
