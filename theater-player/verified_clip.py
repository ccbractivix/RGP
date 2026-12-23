"""Serve a verified immutable clip to VLC without reopening its source path."""

from __future__ import annotations

import hashlib
import http.server
import os
import re
import secrets
import stat
import threading
from pathlib import Path
from urllib.parse import urlsplit


MAX_CLIP_BYTES = 1024 * 1024 * 1024


def load_verified_clip(path: Path, identity: str) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{64}", identity):
        raise ValueError("Invalid clip identity")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as media:
        info = os.fstat(media.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Clip is not a regular file: {path}")
        if info.st_size <= 0 or info.st_size > MAX_CLIP_BYTES:
            raise ValueError(f"Clip is empty or exceeds the 1 GiB limit: {path}")
        data = media.read(info.st_size + 1)
    if len(data) != info.st_size or hashlib.sha256(data).hexdigest() != identity:
        raise ValueError(f"Clip content did not match its approved identity: {path}")
    return data


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    if header is None:
        return (0, size - 1)
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        suffix = int(last)
        if suffix == 0:
            return None
        return (max(0, size - suffix), size - 1)
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        return None
    return (start, end)


class VerifiedClipServer:
    def __init__(self, data: bytes, suffix: str) -> None:
        if not isinstance(data, bytes) or not data or len(data) > MAX_CLIP_BYTES:
            raise ValueError("Clip must be nonempty immutable bytes within the size limit")
        if not re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", suffix):
            raise ValueError("Invalid clip extension")
        route = f"/{secrets.token_urlsafe(32)}{suffix}"

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _format: str, *args: object) -> None:
                pass

            def do_HEAD(self) -> None:
                self.respond(False)

            def do_GET(self) -> None:
                self.respond(True)

            def respond(self, send_body: bool) -> None:
                if urlsplit(self.path).path != route:
                    self.send_error(404)
                    return
                bounds = byte_range(self.headers.get("Range"), len(data))
                if bounds is None:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(data)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                first, last = bounds
                partial = self.headers.get("Range") is not None
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(last - first + 1))
                if partial:
                    self.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
                self.end_headers()
                if send_body:
                    try:
                        self.wfile.write(memoryview(data)[first:last + 1])
                    except (BrokenPipeError, ConnectionResetError):
                        pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._server.server_port}{route}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
