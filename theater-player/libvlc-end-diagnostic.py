#!/usr/bin/env python3
"""Isolated LibVLC event experiment; does not interact with the live player."""

import argparse
import ctypes
import queue
import time
from pathlib import Path


LIBRARY = "/Applications/VLC.app/Contents/MacOS/lib/libvlc.dylib"
PLAYING = 0x104
STOPPED = 0x106
END_REACHED = 0x109
ERROR = 0x10A
EVENT_NAMES = {PLAYING: "playing", STOPPED: "stopped",
               END_REACHED: "end reached", ERROR: "error"}
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path, help="Local short clip to inspect")
    args = parser.parse_args()
    media_path = args.media.expanduser().resolve(strict=True)
    if not media_path.is_file():
        parser.error("media must be a regular file")

    vlc = ctypes.CDLL(LIBRARY)

    def function(name, result, *parameters):
        symbol = getattr(vlc, name)
        symbol.restype = result
        symbol.argtypes = list(parameters)
        return symbol

    ptr = ctypes.c_void_p
    new = function("libvlc_new", ptr, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p))
    release = function("libvlc_release", None, ptr)
    media_new = function("libvlc_media_new_path", ptr, ptr, ctypes.c_char_p)
    media_option = function("libvlc_media_add_option", None, ptr, ctypes.c_char_p)
    media_release = function("libvlc_media_release", None, ptr)
    player_new = function("libvlc_media_player_new_from_media", ptr, ptr)
    player_release = function("libvlc_media_player_release", None, ptr)
    manager_for = function("libvlc_media_player_event_manager", ptr, ptr)
    attach = function("libvlc_event_attach", ctypes.c_int, ptr, ctypes.c_int, CALLBACK, ptr)
    detach = function("libvlc_event_detach", None, ptr, ctypes.c_int, CALLBACK, ptr)
    play = function("libvlc_media_player_play", ctypes.c_int, ptr)
    stop = function("libvlc_media_player_stop", None, ptr)
    options = (ctypes.c_char_p * 1)(b"--no-video")
    instance = new(len(options), options)
    if not instance:
        raise RuntimeError("Could not initialize LibVLC")

    try:
        for interrupted in (False, True):
            events = queue.Queue()
            callbacks = {}
            media = media_new(instance, str(media_path).encode())
            if not media:
                raise RuntimeError("Could not open test media")
            try:
                media_option(media, b":stop-time=8")
                player = player_new(media)
            finally:
                media_release(media)
            if not player:
                raise RuntimeError("Could not create LibVLC player")
            manager = manager_for(player)
            try:
                started_at = time.monotonic()
                for event in EVENT_NAMES:
                    def receive(_event, _context, kind=event):
                        events.put(kind)
                    callback = CALLBACK(receive)
                    if attach(manager, event, callback, None):
                        raise RuntimeError(f"Could not subscribe to {EVENT_NAMES[event]}")
                    callbacks[event] = callback
                if play(player):
                    raise RuntimeError("LibVLC refused to start test clip")
                observed = []
                deadline = time.monotonic() + 30
                stop_at = None
                while time.monotonic() < deadline:
                    try:
                        event = events.get(timeout=0.1)
                        observed.append(event)
                        if event == ERROR:
                            raise RuntimeError("LibVLC reported a playback error")
                        if event == PLAYING and interrupted:
                            stop_at = time.monotonic() + 2
                        if event == END_REACHED or (event == STOPPED and interrupted):
                            break
                    except queue.Empty:
                        pass
                    if stop_at is not None and time.monotonic() >= stop_at:
                        stop(player)
                        stop_at = None
                else:
                    raise RuntimeError("Timed out waiting for LibVLC playback events")
                settle_until = time.monotonic() + 1
                while time.monotonic() < settle_until:
                    try:
                        observed.append(events.get(timeout=0.1))
                    except queue.Empty:
                        pass
                print(("Interrupted" if interrupted else "Timed endpoint") + ":",
                      ", ".join(EVENT_NAMES[event] for event in observed),
                      f"({time.monotonic() - started_at:.1f} seconds)", flush=True)
                if (END_REACHED in observed) == interrupted:
                    raise RuntimeError("Unexpected end-event behavior; do not rely on this result")
            finally:
                stop(player)
                for event, callback in callbacks.items():
                    detach(manager, event, callback, None)
                player_release(player)
    finally:
        release(instance)
    print("Diagnostic passed; this does not enable shutdown or verify content integrity.")


if __name__ == "__main__":
    main()
