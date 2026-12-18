"""Regression tests for the TTRPG soundboard backend and UI logic."""

from __future__ import annotations

import errno
import http.client
import json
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

        # Numbered takes pick lowest numeric take as core (2 before 10) when no audio_tags index is active
        pack_dir = self.root / "Music" / "Vendor" / "Pack"
        pack_dir.mkdir(parents=True)
        (pack_dir / "Signal 2.mp3").write_bytes(b"ID3" + b"\x03" * 16)
        (pack_dir / "Signal 10.mp3").write_bytes(b"ID3" + b"\x04" * 16)
        with mock.patch.object(classifier, "_load_audio_tags", return_value={}):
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

    def test_audio_tags_index_loads_and_classifies_verified_tracks(self) -> None:
        orig_cache = classifier._AUDIO_TAGS_CACHE
        try:
            classifier._AUDIO_TAGS_CACHE = None
            tags = classifier._load_audio_tags()
            self.assertGreater(len(tags), 5000)
            for rel_path, entry in tags.items():
                self.assertIsInstance(rel_path, str)
                self.assertEqual(len(entry), 5, f"Unexpected tag tuple for {rel_path}")
                self.assertIn(entry[0], ("m", "a", "s"))

            # Pick one real non-off-genre entry and one real off-genre entry from the shipped index
            core_rel, core_entry = next(
                (k, v) for k, v in tags.items() if not v[1].startswith("off_")
            )
            off_rel, off_entry = next(
                (k, v) for k, v in tags.items() if v[1].startswith("off_")
            )

            with tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                for rel in (core_rel, off_rel, "Unindexed/ExtraTrack.mp3"):
                    p = root / Path(rel)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(b"ID3" + b"\x00" * 16)

                records = {r["path"]: r for r in classifier.scan_library(root)}
                self.assertTrue(records[core_rel]["audio_verified"])
                self.assertEqual(records[core_rel]["tier"], "core")
                self.assertEqual(records[core_rel]["situation"], core_entry[1])
                self.assertEqual(records[core_rel]["score"], core_entry[2])
                self.assertEqual(records[core_rel]["intensity"], core_entry[3])
                self.assertEqual(records[core_rel]["duration_sec"], core_entry[4])

                self.assertTrue(records[off_rel]["audio_verified"])
                self.assertEqual(records[off_rel]["setting"], "off_genre")
                self.assertEqual(records[off_rel]["tier"], "off_genre")
                self.assertEqual(records[off_rel]["situation"], off_entry[1])

                self.assertFalse(records["Unindexed/ExtraTrack.mp3"]["audio_verified"])
                self.assertEqual(records["Unindexed/ExtraTrack.mp3"]["tier"], "alt")
        finally:
            classifier._AUDIO_TAGS_CACHE = orig_cache

    def test_post_with_body_keeps_http11_keepalive_framed(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/rescan", body=b"{}", headers={"Content-Type": "application/json"})
            resp1 = conn.getresponse()
            resp1.read()
            self.assertEqual(resp1.status, 200)

            conn.request("GET", "/healthz")
            resp2 = conn.getresponse()
            body2 = resp2.read()
            self.assertEqual(resp2.status, 200)
            self.assertEqual(body2, b"ok")
        finally:
            conn.close()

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
    this._innerHTML = "";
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
  get innerHTML() {
    return this._innerHTML;
  }
  set innerHTML(val) {
    this._innerHTML = String(val);
    this.children = [];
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
  { id: "m0", path: "Music/Overland.mp3", title: "Overland", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "music", situation: "mood_overland_travel", situation_label: "Overland & Village", variant: "loop", tier: "core", score: 0.9, intensity: 0.3 },
  { id: "m1", path: "Music/Tavern.mp3", title: "Tavern", vendor: "V<img onerror=1>", pack: "P\"&'", subpack: "", setting: "fantasy", layer: "music", situation: "mood_tavern", situation_label: "Tavern <x>", variant: "loop", tier: "core", score: 0.9, intensity: 0.3 },
  { id: "m2", path: "Music/Battle.mp3", title: "Battle", vendor: "V", pack: "P", subpack: "", setting: "fantasy", layer: "music", situation: "battle_skirmish", situation_label: "Skirmish", variant: "loop", tier: "core", score: 0.9, intensity: 0.8 },
  { id: "a1", path: "Amb/TavernAmb.mp3", title: "Tavern Ambience", vendor: "V", pack: "P", subpack: "", setting: "universal", layer: "ambience", situation: "env_tavern", situation_label: "Env: Tavern", variant: "loop", tier: "core", score: 0.9, intensity: 0.2 },
  { id: "a2", path: "Amb/ForestAmb.mp3", title: "Forest Ambience", vendor: "V", pack: "P", subpack: "", setting: "universal", layer: "ambience", situation: "env_forest", situation_label: "Env: Forest", variant: "loop", tier: "core", score: 0.9, intensity: 0.2 },
  { id: "w1", path: "Amb/RainWx.mp3", title: "Steady Rain", vendor: "V", pack: "P", subpack: "", setting: "universal", layer: "ambience", situation: "wx_rain", situation_label: "Weather: Rain", variant: "loop", tier: "core", score: 0.9, intensity: 0.3 },
  { id: "s1", path: "Sfx/Sword.mp3", title: "Sword Slash", vendor: "V", pack: "P", subpack: "", setting: "universal", layer: "sfx", situation: "sfx_combat_melee", situation_label: "SFX: Combat Melee", variant: "plain", tier: "core", score: 0.9, intensity: 0.7 },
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
  prompt: () => "Camp",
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

  function findSandboxBtn(rowIndex, label) {
    const row = getEl("scenesGrid").children[rowIndex];
    assert(row, `Missing sandbox row ${rowIndex}`);
    const btn = row.children.find(c => c.tagName === "BUTTON" && c.textContent === label);
    assert(btn, `Missing sandbox button "${label}" in row ${rowIndex}`);
    return btn;
  }

  // 0) Next in Mood works on initial load (defaults to mood_overland_travel)
  getEl("musicNextSit").click();
  await new Promise(r => setImmediate(r));
  advanceRaf(2500);
  assert(!decks[0].paused || !decks[1].paused, "Next in Mood on initial load should start music");
  assert(findSandboxBtn(1, "Overland & Village").className.includes("playing-slot"), "Initial Overland slot should be highlighted");

  // Click Mood: Tavern (row 1) -> m1, then mid-crossfade click Battle: Skirmish (row 0) -> m2
  findSandboxBtn(1, "Tavern").click();
  await new Promise(r => setImmediate(r));
  advanceRaf(2500);
  assert(!decks[0].paused || !decks[1].paused, "A music deck should be playing");
  assert(!getEl("musicMeta").innerHTML.includes("<img"), "musicMeta must escape HTML metadata");
  assert(getEl("musicMeta").innerHTML.includes("&lt;img onerror=1&gt;"), "musicMeta must render escaped vendor");
  assert(findSandboxBtn(1, "Tavern").className.includes("playing-slot"), "Active music slot should be highlighted");

  // 1) Fade All during crossfade must pause BOTH music decks
  findSandboxBtn(0, "Skirmish").click(); // crossfade starts
  await new Promise(r => setImmediate(r));
  advanceRaf(500); // mid-crossfade: both decks active
  assert(!decks[0].paused && !decks[1].paused, "Both decks should be active mid-crossfade");

  // Setting Master volume to 0 mid-crossfade must mute both outgoing and incoming decks
  const masterEl = getEl("masterVol");
  masterEl.value = "0";
  for (const fn of (masterEl._listeners.get("input") || [])) fn({ target: masterEl });
  advanceRaf(100);
  assert.strictEqual(decks[0].volume, 0, "Deck 0 must be silent when master volume is 0 mid-crossfade");
  assert.strictEqual(decks[1].volume, 0, "Deck 1 must be silent when master volume is 0 mid-crossfade");
  masterEl.value = "0.85";
  for (const fn of (masterEl._listeners.get("input") || [])) fn({ target: masterEl });
  advanceRaf(100);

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
  assert(!findSandboxBtn(0, "Skirmish").className.includes("playing-slot"), "Stopped music slot must not remain highlighted");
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

  // 4) Environment (single-slot, row 2) + stackable Weather (row 3) behavior
  findSandboxBtn(2, "Tavern").click(); // starts a1
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 1, "Environment Tavern should add 1 ambience layer");

  findSandboxBtn(3, "Rain").click(); // stacks w1 on top of a1
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 2, "Weather Rain should stack on top of Environment");

  findSandboxBtn(2, "Forest").click(); // replaces a1 with a2, keeps w1
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 2, "Switching Environment should replace previous Env without removing Weather");

  // Save custom scene (Forest + Rain), clear ambience, restore it, and verify Env + Weather slot ownership is preserved
  getEl("saveSceneBtn").click();
  getEl("clearAmbBtn").click();
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 0, "Clear Ambience should remove all layers");
  const savedRow = getEl("scenesGrid").children[4];
  assert(savedRow && savedRow.children[1], "Saved custom scene button should render");
  savedRow.children[1].click();
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 2, "Restoring saved scene should restore Forest + Rain");
  findSandboxBtn(2, "Tavern").click(); // must replace Forest, keeping Rain (still 2)
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 2, "Switching Environment after scene restore must replace restored Env without removing Weather");
  findSandboxBtn(2, "Forest").click(); // back to Forest + Rain
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);

  findSandboxBtn(3, "Rain").click(); // toggles w1 off, leaves a2
  await new Promise(r => setImmediate(r));
  advanceRaf(1500);
  assert.strictEqual(getEl("ambCount").textContent, 1, "Clicking active Weather again should toggle it off");

  // 5) Starting a new Environment bed during Fade All must NOT wipe the new ambience when Fade All finishes
  const oldAmbAudio = FakeAudio.instances.find(a => !a.paused && a.src.includes("/audio/id/a2"));
  assert(oldAmbAudio, "Forest ambience should be active before Fade All");

  getEl("fadeAllBtn").click(); // captures oldAmbAudio
  advanceRaf(500);
  findSandboxBtn(2, "Tavern").click(); // replaces a2 with a1 during Fade All
  await new Promise(r => setImmediate(r));
  const newAmbAudio = FakeAudio.instances[FakeAudio.instances.length - 1];
  assert.notStrictEqual(newAmbAudio, oldAmbAudio, "New environment should create a new ambience audio");

  advanceRaf(2500); // Fade All completion callback runs
  assert(oldAmbAudio.paused, "Old ambience captured by Fade All should be paused");
  assert(!newAmbAudio.paused, "New environment ambience must remain playing after prior Fade All completes");
  assert.strictEqual(getEl("ambCount").textContent, 1, "New environment ambience must remain in ambienceLayers");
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
