"""Regression tests for the TTRPG soundboard backend and UI logic."""

from __future__ import annotations

import errno
import http.client
import json
import re
import shutil
import subprocess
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
        self._orig_cooldown = server.RESCAN_COOLDOWN_SECONDS
        server.RESCAN_COOLDOWN_SECONDS = 0.0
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
        server.RESCAN_COOLDOWN_SECONDS = self._orig_cooldown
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
        etag = headers.get("ETag")
        self.assertIsNotNone(etag)

        # Matching If-Range returns 206; mismatched If-Range ignores Range and returns full 200
        status, _, raw = self._request(
            "GET", "/audio/Combat/B_Battle.mp3", headers={"Range": "bytes=0-2", "If-Range": etag}
        )
        self.assertEqual(status, 206)
        self.assertEqual(raw, b"ID3")

        status, _, raw = self._request(
            "GET", "/audio/Combat/B_Battle.mp3", headers={"Range": "bytes=0-2", "If-Range": '"stale-etag"'}
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(raw), 67)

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

    def test_scan_propagates_lstat_io_error_and_sorts_numbered_takes(self) -> None:
        # lstat EIO during scan must propagate (and yield 503 on rescan) instead of being swallowed
        with mock.patch.object(
            classifier.os, "lstat", side_effect=OSError(errno.EIO, "Simulated SMB lstat error")
        ):
            with self.assertRaises(OSError):
                classifier.scan_library(self.root)
            status, _, _ = self._request("POST", "/api/rescan")
            self.assertEqual(status, 503)

        # Numbered takes pick lowest numeric take as core (2 before 10)
        pack_dir = self.root / "Music" / "Vendor" / "Pack"
        pack_dir.mkdir(parents=True)
        (pack_dir / "Signal 2.mp3").write_bytes(b"ID3" + b"\x03" * 16)
        (pack_dir / "Signal 10.mp3").write_bytes(b"ID3" + b"\x04" * 16)
        records = {r["title"]: r for r in classifier.scan_library(self.root)}
        self.assertEqual(records["Signal 2"]["tier"], "core")
        self.assertEqual(records["Signal 10"]["tier"], "alt")
        self.assertEqual(records["Signal 10"]["variant"], "numbered_alt")

        # Literal backslash in POSIX filename is preserved and served
        bs_file = self.root / "Combat" / "Rain\\Night.mp3"
        bs_file.write_bytes(b"ID3" + b"\x05" * 16)
        status, _, _ = self._request("POST", "/api/rescan")
        self.assertEqual(status, 200)
        status, _, body = self._request("GET", "/api/catalog")
        tracks = {t["path"]: t for t in json.loads(body)["tracks"]}
        self.assertIn("Combat/Rain\\Night.mp3", tracks)
        bs_id = tracks["Combat/Rain\\Night.mp3"]["id"]
        status, _, raw = self._request("GET", f"/audio/id/{bs_id}")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"ID3\x05"))

    def test_rescan_cooldown_returns_429(self) -> None:
        server.RESCAN_COOLDOWN_SECONDS = 60.0
        status, _, body = self._request("POST", "/api/rescan")
        self.assertEqual(status, 429)
        self.assertIn("cooldown", json.loads(body)["error"])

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

    def test_frontend_playback_sequences_behavior(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")

        js_harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const html = fs.readFileSync(process.argv[1], "utf8");
const m = html.match(/<script>([\s\S]*?)<\/script>/);
assert(m, "Missing <script> block in index.html");

let nowMs = 1000;
let nextRafId = 1;
const rafQueue = new Map();

class FakeAudio {
  constructor(src = "") {
    this.src = src;
    this.volume = 1;
    this.loop = false;
    this.paused = true;
    this.currentTime = 0;
    this.duration = 120;
    this._listeners = new Map();
    FakeAudio.instances.push(this);
  }
  play() {
    this.paused = false;
    return Promise.resolve();
  }
  pause() {
    this.paused = true;
  }
  addEventListener(ev, fn) {
    if (!this._listeners.has(ev)) this._listeners.set(ev, []);
    this._listeners.get(ev).push(fn);
  }
}
FakeAudio.instances = [];

class FakeElement {
  constructor(tag = "div", id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.value = "";
    this.checked = true;
    this.textContent = "";
    this.innerHTML = "";
    this.className = "";
    this.dataset = {};
    this.style = {};
    this.children = [];
    this._listeners = new Map();
    this.classList = {
      add: () => {},
      remove: () => {},
      contains: () => false,
    };
  }
  addEventListener(ev, fn) {
    if (!this._listeners.has(ev)) this._listeners.set(ev, []);
    this._listeners.get(ev).push(fn);
  }
  click() {
    for (const fn of (this._listeners.get("click") || [])) {
      fn({ target: this, preventDefault() {}, stopPropagation() {} });
    }
  }
  appendChild(child) {
    if (child && child._isFragment) {
      this.children.push(...child.children);
    } else {
      this.children.push(child);
    }
    return child;
  }
  querySelector(sel) {
    if (sel.startsWith(".")) {
      const cls = sel.slice(1);
      if (!this._subBtns) this._subBtns = new Map();
      if (!this._subBtns.has(cls)) this._subBtns.set(cls, new FakeElement("button"));
      return this._subBtns.get(cls);
    }
    if (sel === 'input[type="range"]') {
      if (!this._rangeEl) this._rangeEl = new FakeElement("input");
      return this._rangeEl;
    }
    return null;
  }
  querySelectorAll() { return []; }
  focus() {}
  blur() {}
}

const elements = new Map();
function getEl(id) {
  if (!elements.has(id)) {
    const el = new FakeElement("div", id);
    if (id === "fadeSecs") el.value = "2";
    if (id === "musicLoop" || id === "coreOnly") el.checked = true;
    elements.set(id, el);
  }
  return elements.get(id);
}

const tracks = [
  { id: "m1", path: "Music/Tavern.mp3", title: "Tavern", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "music", situation: "fantasy_tavern_town", situation_label: "Tavern", variant: "loop", tier: "core" },
  { id: "m2", path: "Music/Battle.mp3", title: "Battle", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "music", situation: "fantasy_combat", situation_label: "Combat", variant: "loop", tier: "core" },
  { id: "a1", path: "Amb/TavernRain.mp3", title: "Tavern Rain", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "ambience", situation: "amb_tavern", situation_label: "Amb", variant: "loop", tier: "core" },
  { id: "a2", path: "Amb/FireBattle.mp3", title: "Fire Storm", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "ambience", situation: "amb_fire", situation_label: "Amb", variant: "loop", tier: "core" },
  { id: "s1", path: "Sfx/Sword.mp3", title: "Sword Slash", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "sfx", situation: "sfx_combat", situation_label: "SFX", variant: "plain", tier: "core" },
];

const store = new Map();
const sandbox = {
  Audio: FakeAudio,
  console,
  Math,
  Number,
  String,
  Array,
  Map,
  Set,
  JSON,
  encodeURIComponent,
  parseFloat,
  parseInt,
  performance: { now: () => nowMs },
  requestAnimationFrame(fn) {
    const id = nextRafId++;
    rafQueue.set(id, fn);
    return id;
  },
  cancelAnimationFrame(id) {
    rafQueue.delete(id);
  },
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: () => 1,
  clearTimeout: () => {},
  prompt: () => null,
  localStorage: {
    getItem: k => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
  },
  fetch: async (url) => ({
    ok: true,
    status: 200,
    json: async () => ({ total: tracks.length, returned: tracks.length, scanned_at: 1, scan_ms: 5, tracks }),
  }),
  document: {
    getElementById: getEl,
    createElement: tag => new FakeElement(tag),
    createDocumentFragment: () => ({ _isFragment: true, children: [], appendChild(c) { this.children.push(c); } }),
    addEventListener: () => {},
  },
};

function advanceRaf(deltaMs) {
  nowMs += deltaMs;
  const pending = Array.from(rafQueue.entries());
  rafQueue.clear();
  for (const [, fn] of pending) fn(nowMs);
}

async function run() {
  vm.runInNewContext(m[1], sandbox);
  // Wait for loadCatalog() microtasks
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const decks = FakeAudio.instances.slice(0, 2);
  assert.strictEqual(decks.length, 2, "Expected 2 music decks");

  // Click first starter scene (Tavern -> m1 + a1), then mid-crossfade click Combat (m2 + a2)
  const sceneButtons = getEl("scenesGrid").children;
  sceneButtons[0].click(); // Tavern
  await new Promise(r => setImmediate(r));
  advanceRaf(2500);
  assert(!decks[0].paused || !decks[1].paused, "A music deck should be playing");

  // 1) Fade All during crossfade must pause BOTH music decks
  sceneButtons[4].click(); // Combat crossfade starts
  await new Promise(r => setImmediate(r));
  advanceRaf(500); // mid-crossfade: both decks active
  assert(!decks[0].paused && !decks[1].paused, "Both decks should be active mid-crossfade");
  getEl("fadeAllBtn").click();
  advanceRaf(1250);
  advanceRaf(1500);
  assert(decks[0].paused && decks[1].paused, "Fade All during crossfade must pause both decks");

  // 2) Play after Fade All / Stop Music must restore audible volume (> 0)
  getEl("musicPlayPause").click();
  const activeAfterFade = decks.find(d => !d.paused);
  assert(activeAfterFade && activeAfterFade.volume > 0.5, "Play after Fade All must restore music volume");

  getEl("musicStop").click();
  assert(decks[0].paused && decks[1].paused, "Stop Music must pause both decks");
  getEl("musicPlayPause").click();
  const activeAfterStop = decks.find(d => !d.paused);
  assert(activeAfterStop && activeAfterStop.volume > 0.5, "Play after Stop Music must restore music volume");

  // 3) Stop Music during Fade All must NOT leave SFX stuck at partial volume
  const padButtons = getEl("padGrid").children;
  assert(padButtons.length >= 1, "Expected seeded SFX pad");
  const beforeSfxCount = FakeAudio.instances.length;
  padButtons[0].click();
  const sfxAudio = FakeAudio.instances[beforeSfxCount];
  assert(sfxAudio && !sfxAudio.paused, "SFX audio should be playing");

  getEl("fadeAllBtn").click();
  advanceRaf(1000); // 40% through fadeAllOut
  getEl("musicStop").click(); // must only stop music, not cancel SFX fade
  advanceRaf(2000); // finish remaining fadeAllOut
  assert(sfxAudio.paused, "SFX must finish fading and pause even if Stop Music was clicked during Fade All");

  // 4) Starting a new scene during Fade All must NOT wipe the new scene's ambience when Fade All finishes
  sceneButtons[0].click(); // Tavern -> starts a1 ambience
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  const oldAmbAudio = FakeAudio.instances[FakeAudio.instances.length - 1];
  assert.strictEqual(getEl("ambCount").textContent, 1, "Old ambience should be active");

  getEl("fadeAllBtn").click(); // captures oldAmbAudio
  advanceRaf(500);
  sceneButtons[2].click(); // Combat during Fade All -> replaces ambience with a2
  await new Promise(r => setImmediate(r));
  const newAmbAudio = FakeAudio.instances[FakeAudio.instances.length - 1];
  assert.notStrictEqual(newAmbAudio, oldAmbAudio, "New scene should create a new ambience audio");

  advanceRaf(2500); // Fade All completion callback runs
  assert(oldAmbAudio.paused, "Old ambience captured by Fade All should be paused");
  assert(!newAmbAudio.paused, "New scene ambience must remain playing after prior Fade All completes");
  assert.strictEqual(getEl("ambCount").textContent, 1, "New scene ambience must remain in ambienceLayers");
}

run().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node, "-e", js_harness, str(APP_DIR / "index.html")],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Frontend behavioral test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
