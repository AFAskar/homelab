#!/usr/bin/env python3
"""Zero-dependency TTRPG Layered Web Soundboard HTTP server.

Runs identically:
- Locally on a laptop (offline travel): python3 server.py
- In Kubernetes (k3s): AUDIO_ROOT=/audio PORT=8080 HOST=0.0.0.0 python3 /app/server.py
"""

from __future__ import annotations

import errno
import json
import mimetypes
import os
import re
import signal
import stat
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from classifier import AUDIO_EXTS, scan_library

APP_DIR = Path(__file__).resolve().parent
INDEX_HTML = APP_DIR / "index.html"

AUDIO_ROOT = Path(os.environ.get("AUDIO_ROOT", str(APP_DIR.parent))).resolve()
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8787"))
RESCAN_COOLDOWN_SECONDS = float(os.environ.get("RESCAN_COOLDOWN_SECONDS", "5"))

# Register opus explicitly (not always in minimal alpine /etc/mime.types)
mimetypes.add_type("audio/ogg; codecs=opus", ".opus")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/mp4", ".m4a")

RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class ScanInProgressError(RuntimeError):
    """Raised when a non-blocking rescan is requested while another scan is running."""


class RescanCooldownError(RuntimeError):
    """Raised when a rescan is requested before the cooldown window has elapsed."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"rescan cooldown active; retry in {retry_after:.1f}s")
        self.retry_after = retry_after


class LibraryState:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self.tracks: list[dict] = []
        self.by_id: dict[str, dict] = {}
        self.by_path: dict[str, dict] = {}
        self.scanned_at: float = 0.0
        self._last_scan_mono: float | None = None
        self.scan_ms: int = 0
        self.rescan(enforce_cooldown=False)

    def rescan(self, *, blocking: bool = True, enforce_cooldown: bool = True) -> dict:
        if not self._scan_lock.acquire(blocking=blocking):
            raise ScanInProgressError("rescan already in progress")
        try:
            if enforce_cooldown and RESCAN_COOLDOWN_SECONDS > 0 and self._last_scan_mono is not None:
                elapsed = time.monotonic() - self._last_scan_mono
                if elapsed < RESCAN_COOLDOWN_SECONDS:
                    raise RescanCooldownError(RESCAN_COOLDOWN_SECONDS - elapsed)
            t0 = time.monotonic()
            tracks = scan_library(self.root)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            by_id = {t["id"]: t for t in tracks}
            by_path = {t["path"]: t for t in tracks}
            with self._lock:
                self.tracks = tracks
                self.by_id = by_id
                self.by_path = by_path
                self.scanned_at = time.time()
                self._last_scan_mono = time.monotonic()
                self.scan_ms = elapsed_ms
            return {"count": len(tracks), "scan_ms": elapsed_ms}
        finally:
            self._scan_lock.release()

    def snapshot(self) -> tuple[list[dict], float, int]:
        with self._lock:
            return self.tracks, self.scanned_at, self.scan_ms

    def get_track(self, track_id: str) -> dict | None:
        with self._lock:
            return self.by_id.get(track_id)

    def get_track_by_path(self, rel_path: str) -> dict | None:
        with self._lock:
            return self.by_path.get(rel_path)


STATE: LibraryState | None = None


def safe_audio_path(rel_path: str) -> Path | None:
    if not rel_path or "\x00" in rel_path or rel_path.startswith("/"):
        return None
    if os.sep == "\\" and "\\" in rel_path:
        return None
    parts = Path(rel_path).parts
    if not parts:
        return None
    curr = AUDIO_ROOT
    last_st: os.stat_result | None = None
    for idx, part in enumerate(parts):
        if part in ("", ".", ".."):
            return None
        curr = curr / part
        try:
            st = os.lstat(curr)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if stat.S_ISLNK(st.st_mode):
            return None
        is_last = idx == len(parts) - 1
        if not is_last and not stat.S_ISDIR(st.st_mode):
            return None
        if is_last:
            last_st = st
    if last_st is None or not stat.S_ISREG(last_st.st_mode):
        return None
    try:
        curr.relative_to(AUDIO_ROOT)
    except ValueError:
        return None
    if curr.suffix.lower() not in AUDIO_EXTS:
        return None
    return curr


class SoundboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A002
        if os.environ.get("ACCESS_LOG", "0") == "1":
            super().log_message(fmt, *args)

    def _send_json(self, payload: object, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, raw: bytes, content_type: str, status: int = 200, cache: str = "no-cache") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            return
        if parsed.path.startswith("/audio/"):
            self._serve_audio(parsed.path[len("/audio/"):], head_only=True)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _drain_small_body(self, max_bytes: int = 4096) -> bool:
        """Consume a small Content-Length body to keep HTTP/1.1 keep-alive framed.

        Returns False after sending an error and closing the connection if the
        request uses Transfer-Encoding, an invalid Content-Length, or exceeds max_bytes.
        """
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self.send_error(HTTPStatus.BAD_REQUEST, "Transfer-Encoding not supported")
            return False
        cl_hdr = self.headers.get("Content-Length")
        if cl_hdr is None:
            return True
        try:
            cl = int(cl_hdr.strip())
        except ValueError:
            self.close_connection = True
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
            return False
        if cl < 0:
            self.close_connection = True
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
            return False
        if cl > max_bytes:
            self.close_connection = True
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return False
        remaining = cl
        while remaining > 0:
            chunk = self.rfile.read(remaining)
            if not chunk:
                self.close_connection = True
                self.send_error(HTTPStatus.BAD_REQUEST, "Incomplete request body")
                return False
            remaining -= len(chunk)
        return True

    def do_POST(self) -> None:
        if not self._drain_small_body():
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/rescan":
            assert STATE is not None
            try:
                info = STATE.rescan(blocking=False)
            except ScanInProgressError:
                self._send_json({"error": "rescan already in progress"}, status=HTTPStatus.CONFLICT)
                return
            except RescanCooldownError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.TOO_MANY_REQUESTS)
                return
            except OSError as exc:
                self._send_json({"error": f"library scan failed: {exc}"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self._send_json(info)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/healthz":
            self._send_bytes(b"ok", "text/plain; charset=utf-8", cache="no-store")
            return

        if path == "/" or path == "/index.html":
            raw = INDEX_HTML.read_bytes()
            self._send_bytes(raw, "text/html; charset=utf-8", cache="no-cache")
            return

        if path == "/api/catalog":
            assert STATE is not None
            tracks, scanned_at, scan_ms = STATE.snapshot()
            qs = parse_qs(parsed.query)
            tier = qs.get("tier", ["all"])[0]
            if tier == "core":
                out = [t for t in tracks if t["tier"] == "core"]
            elif tier == "table":
                out = [t for t in tracks if t["tier"] in ("core", "alt")]
            else:
                out = tracks
            self._send_json({
                "total": len(tracks),
                "returned": len(out),
                "scanned_at": scanned_at,
                "scan_ms": scan_ms,
                "tracks": out,
            })
            return

        if path.startswith("/audio/"):
            self._serve_audio(path[len("/audio/"):], head_only=False)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def _serve_audio(self, raw_subpath: str, head_only: bool) -> None:
        assert STATE is not None
        decoded = unquote(raw_subpath)
        file_path: Path | None = None

        # Support /audio/id/<stable_id> or /audio/<indexed_rel_path>
        # Only indexed audio files from the catalog may be served.
        if decoded.startswith("id/"):
            tid = decoded[3:]
            if not tid or "/" in tid:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            rec = STATE.get_track(tid)
        else:
            rec = STATE.get_track_by_path(decoded)

        if rec is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        try:
            file_path = safe_audio_path(rec["path"])
            if file_path is not None:
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(file_path, flags)
            else:
                fd = -1
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.ELOOP):
                self.send_error(HTTPStatus.NOT_FOUND)
            else:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
            return

        if file_path is None or fd < 0:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        try:
            with os.fdopen(fd, "rb") as f:
                try:
                    st = os.fstat(f.fileno())
                except OSError:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                if not stat.S_ISREG(st.st_mode):
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return

                file_size = st.st_size
                etag = f'"{st.st_mtime_ns:x}-{file_size:x}"'
                ctype, _ = mimetypes.guess_type(str(file_path))
                if not ctype:
                    ctype = "application/octet-stream"

                range_hdr = self.headers.get("Range")
                if_range = self.headers.get("If-Range")
                if range_hdr and if_range and if_range.strip() != etag:
                    range_hdr = None
                if not range_hdr and self.headers.get("If-None-Match") == etag:
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "private, max-age=3600, must-revalidate")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    return

                start = 0
                end = file_size - 1
                status = HTTPStatus.OK

                if range_hdr:
                    m = RANGE_RE.match(range_hdr.strip())
                    if not m:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    s_str, e_str = m.groups()
                    if s_str == "" and e_str == "":
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if s_str == "":
                        suffix = int(e_str)
                        start = max(0, file_size - suffix)
                    else:
                        start = int(s_str)
                        if e_str != "":
                            end = min(file_size - 1, int(e_str))
                    if start >= file_size or start > end:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = HTTPStatus.PARTIAL_CONTENT

                length = end - start + 1
                chunk_size = 65536
                first_chunk = b""
                if not head_only and length > 0:
                    try:
                        f.seek(start)
                        first_chunk = f.read(min(chunk_size, length))
                    except OSError:
                        self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                        return
                    if not first_chunk:
                        self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                        return

                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, max-age=3600, must-revalidate")
                self.send_header("X-Content-Type-Options", "nosniff")
                if status == HTTPStatus.PARTIAL_CONTENT:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.end_headers()

                if head_only:
                    return

                remaining = length
                if first_chunk:
                    self.wfile.write(first_chunk)
                    remaining -= len(first_chunk)
                while remaining > 0:
                    data = f.read(min(chunk_size, remaining))
                    if not data:
                        self.close_connection = True
                        break
                    self.wfile.write(data)
                    remaining -= len(data)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except OSError:
            self.close_connection = True


def main() -> None:
    global STATE
    if not AUDIO_ROOT.is_dir():
        print(f"ERROR: AUDIO_ROOT does not exist or is not a directory: {AUDIO_ROOT}", file=sys.stderr)
        sys.exit(1)

    STATE = LibraryState(AUDIO_ROOT)
    tracks, _, scan_ms = STATE.snapshot()
    print(f"TTRPG Soundboard indexed {len(tracks):,} tracks from {AUDIO_ROOT} in {scan_ms}ms", flush=True)

    server = ThreadingHTTPServer((HOST, PORT), SoundboardHandler)
    server.daemon_threads = True

    def _shutdown(signum, _frame) -> None:
        print(f"Received signal {signum}, shutting down...", flush=True)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print(f"Listening on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
