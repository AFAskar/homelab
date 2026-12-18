"""Regression tests for the TTRPG soundboard backend and UI logic."""

from __future__ import annotations

import errno
import http.client
import json
import re
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1] / "manifests" / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import classifier  # noqa: E402
import server  # noqa: E402


class SoundboardBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        combat = self.root / "Combat"
        combat.mkdir(parents=True)
        (combat / "B_Battle.mp3").write_bytes(b"ID3" + b"\x01" * 64)
        (self.root / "evil.html").write_text("<script>alert(1)</script>", encoding="utf-8")

        self._orig_root = server.AUDIO_ROOT
        self._orig_state = server.STATE
        server.AUDIO_ROOT = self.root.resolve()
        server.STATE = server.LibraryState(server.AUDIO_ROOT)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.SoundboardHandler)
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=5)
        server.AUDIO_ROOT = self._orig_root
        server.STATE = self._orig_state
        self._tmp.cleanup()

    def _request(
        self, method: str, path: str, headers: dict[str, str] | None = None
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, resp.headers, body
        finally:
            conn.close()

    def test_failed_rescan_preserves_healthy_catalog_and_returns_503(self) -> None:
        status, _, body = self._request("GET", "/api/catalog")
        self.assertEqual(status, 200)
        initial = json.loads(body)
        self.assertEqual(initial["total"], 1)

        def failing_walk(top: str, onerror=None, **kwargs):
            err = OSError(errno.EIO, "Simulated SMB I/O error", top)
            if onerror is not None:
                onerror(err)
            return iter(())

        with mock.patch.object(classifier.os, "walk", side_effect=failing_walk):
            with self.assertRaises(OSError):
                classifier.scan_library(self.root)

            status, _, body = self._request("POST", "/api/rescan")
            self.assertEqual(status, 503)
            self.assertIn("error", json.loads(body))

        status, _, body = self._request("GET", "/api/catalog")
        self.assertEqual(status, 200)
        after = json.loads(body)
        self.assertEqual(after["total"], 1)
        self.assertEqual(after["tracks"][0]["path"], "Combat/B_Battle.mp3")

    def test_track_ids_remain_stable_when_earlier_files_are_added(self) -> None:
        status, _, body = self._request("GET", "/api/catalog")
        self.assertEqual(status, 200)
        before_tracks = json.loads(body)["tracks"]
        b_id_before = before_tracks[0]["id"]

        (self.root / "Combat" / "A_Alpha.mp3").write_bytes(b"ID3" + b"\x02" * 32)
        status, _, _ = self._request("POST", "/api/rescan")
        self.assertEqual(status, 200)

        status, _, body = self._request("GET", "/api/catalog")
        self.assertEqual(status, 200)
        by_path = {t["path"]: t["id"] for t in json.loads(body)["tracks"]}
        self.assertEqual(by_path["Combat/B_Battle.mp3"], b_id_before)
        self.assertNotEqual(by_path["Combat/A_Alpha.mp3"], b_id_before)

        # Verify ETag / If-None-Match cache revalidation works on stable IDs
        status, headers, raw = self._request("GET", f"/audio/id/{b_id_before}")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"ID3\x01"))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        etag = headers.get("ETag")
        self.assertIsNotNone(etag)

        status, _, body = self._request("GET", f"/audio/id/{b_id_before}", headers={"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")

    def test_concurrent_rescan_returns_409_without_duplicate_walk(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        walk_calls = 0
        orig_scan = server.scan_library

        def slow_scan(root: Path):
            nonlocal walk_calls
            walk_calls += 1
            entered.set()
            release.wait(timeout=5)
            return orig_scan(root)

        results: dict[str, int] = {}

        def run_first() -> None:
            results["first"], _, _ = self._request("POST", "/api/rescan")

        with mock.patch.object(server, "scan_library", side_effect=slow_scan):
            t1 = threading.Thread(target=run_first)
            t1.start()
            self.assertTrue(entered.wait(timeout=5), "First scan did not start")

            status2, _, body2 = self._request("POST", "/api/rescan")
            release.set()
            t1.join(timeout=5)

        self.assertEqual(results["first"], 200)
        self.assertEqual(status2, 409)
        self.assertIn("already in progress", json.loads(body2)["error"])
        self.assertEqual(walk_calls, 1)

    def test_audio_endpoint_blocks_non_audio_files_and_serves_indexed_audio(self) -> None:
        # Colocated HTML file inside AUDIO_ROOT must never be served
        status, _, _ = self._request("GET", "/audio/evil.html")
        self.assertEqual(status, 404)

        # Indexed audio works via relative path and supports Range requests
        status, headers, raw = self._request(
            "GET", "/audio/Combat/B_Battle.mp3", headers={"Range": "bytes=0-2"}
        )
        self.assertEqual(status, 206)
        self.assertEqual(raw, b"ID3")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_symlink_to_non_audio_inside_root_is_rejected(self) -> None:
        # Symlink with an audio extension pointing to a non-audio file inside AUDIO_ROOT
        link_file = self.root / "Combat" / "disguised.mp3"
        link_file.symlink_to(self.root / "evil.html")

        # Symlinked directory inside AUDIO_ROOT
        link_dir = self.root / "LinkedCombat"
        link_dir.symlink_to(self.root / "Combat")

        # Hidden audio file (e.g. AppleDouble metadata) should also be skipped
        (self.root / "Combat" / "._B_Battle.mp3").write_bytes(b"ID3" + b"\x00" * 16)

        # Neither symlinks nor hidden files should be indexed by scan_library
        records = classifier.scan_library(self.root)
        paths = [r["path"] for r in records]
        self.assertEqual(paths, ["Combat/B_Battle.mp3"])

        # safe_audio_path must reject both symlinks directly
        self.assertIsNone(server.safe_audio_path("Combat/disguised.mp3"))
        self.assertIsNone(server.safe_audio_path("LinkedCombat/B_Battle.mp3"))

        # Rescan and verify HTTP /audio/* rejects the symlinked paths
        status, _, _ = self._request("POST", "/api/rescan")
        self.assertEqual(status, 200)
        status, _, _ = self._request("GET", "/audio/Combat/disguised.mp3")
        self.assertEqual(status, 404)
        status, _, _ = self._request("GET", "/audio/LinkedCombat/B_Battle.mp3")
        self.assertEqual(status, 404)

    def test_serve_audio_handles_vanished_file_and_io_error(self) -> None:
        # File vanishes between indexing and request -> 404
        (self.root / "Combat" / "B_Battle.mp3").unlink()
        status, _, _ = self._request("GET", "/audio/Combat/B_Battle.mp3")
        self.assertEqual(status, 404)

        # Recreate file and simulate SMB EIO on os.lstat inside safe_audio_path -> 503
        (self.root / "Combat" / "B_Battle.mp3").write_bytes(b"ID3" + b"\x01" * 64)
        with mock.patch.object(
            server.os, "lstat", side_effect=OSError(errno.EIO, "Simulated SMB I/O error")
        ):
            status, _, _ = self._request("GET", "/audio/Combat/B_Battle.mp3")
            self.assertEqual(status, 503)

        # Simulate TOCTOU vanish between safe_audio_path and os.open -> 404
        with mock.patch.object(
            server.os, "open", side_effect=FileNotFoundError(errno.ENOENT, "vanished")
        ):
            status, _, _ = self._request("GET", "/audio/Combat/B_Battle.mp3")
            self.assertEqual(status, 404)

        # Simulate SMB EIO on os.open -> 503
        with mock.patch.object(
            server.os, "open", side_effect=OSError(errno.EIO, "Simulated SMB I/O error")
        ):
            status, _, _ = self._request("GET", "/audio/Combat/B_Battle.mp3")
            self.assertEqual(status, 503)

    def test_index_html_escapes_metadata_and_fades_all_decks_and_sfx(self) -> None:
        html = (APP_DIR / "index.html").read_text(encoding="utf-8")

        # updateMusicUI must escape vendor, pack, setting, and situation_label
        m_ui = re.search(r"function updateMusicUI\(\)\s*\{.*?\n  \}", html, re.S)
        self.assertIsNotNone(m_ui)
        ui_body = m_ui.group(0)
        for field in (
            "currentMusicTrack.setting",
            "currentMusicTrack.situation_label",
            "currentMusicTrack.vendor",
            "currentMusicTrack.pack",
        ):
            self.assertIn(f"escapeHtml({field})", ui_body)

        # fadeAllOut must iterate over both musicDecks and activeSfx
        m_fade = re.search(r"function fadeAllOut\(.*?\)\s*\{.*?\n  \}", html, re.S)
        self.assertIsNotNone(m_fade)
        fade_body = m_fade.group(0)
        self.assertIn("musicDecks.map", fade_body)
        self.assertIn("activeSfx", fade_body)
        self.assertNotIn("const deck = musicDecks[activeDeckIdx]", fade_body)

        # musicPlayPause must cancel active fadeRaf and restore volume on resume
        m_pp = re.search(r'\$\("musicPlayPause"\)\.addEventListener\("click",\s*\(\)\s*=>\s*\{.*?\n  \}\);', html, re.S)
        self.assertIsNotNone(m_pp)
        pp_body = m_pp.group(0)
        self.assertIn("cancelAnimationFrame(fadeRaf)", pp_body)
        self.assertIn("deck.volume = Math.max(0, Math.min(1, musicVolume * masterVolume))", pp_body)

        # addAmbience must coerce and clamp vol to prevent unescaped localStorage injection
        m_amb = re.search(r"function addAmbience\(.*?\)\s*\{.*?\n  \}", html, re.S)
        self.assertIsNotNone(m_amb)
        amb_body = m_amb.group(0)
        self.assertIn("Math.max(0, Math.min(1, Number(vol) || 0))", amb_body)


if __name__ == "__main__":
    unittest.main()
