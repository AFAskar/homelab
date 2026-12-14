"""Exercise the deployment startup script using only synthetic, local Git data."""
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


class RecoveryTest(unittest.TestCase):
    def test_reader_and_volume_setup_pull_latest_on_start(self):
        manifest = Path(__file__).parent / "manifests/deployment.yaml"
        pod = yaml.safe_load(manifest.read_text())["spec"]["template"]["spec"]
        for group, name in (("initContainers", "volume-permissions"), ("containers", "mpmb-reader")):
            with self.subTest(container=name):
                container = next(c for c in pod[group] if c["name"] == name)
                self.assertEqual(container["image"], "ghcr.io/afaskar/mpmpacrobatlinux:latest")
                self.assertEqual(container["imagePullPolicy"], "Always")

    def test_restart_and_relocation(self):
        manifest = Path(__file__).parent / "manifests/deployment.yaml"
        container = yaml.safe_load(manifest.read_text())["spec"]["template"]["spec"]["containers"][0]
        script, launch = container["command"][-1].rsplit("exec ", 1)
        self.assertEqual(launch.strip(), "/usr/local/bin/mpmb-reader serve")
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        remote = base / "remote"

        def git(root, *args):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "-C", str(root), *args], check=True, capture_output=True)

        def start(host, ok=True):
            host.mkdir(exist_ok=True)
            env = dict(os.environ, MPMB_DATA_DIR=str(host / "library"),
                       MPMB_GIT_REPO=str(remote), MPMB_GIT_BRANCH="main")
            run = subprocess.run(["sh", "-ec", script.replace("/data/sheets", str(host))],
                                 env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode == 0, ok, run.stderr)

        def commit(root, text):
            (root / "sheet.pdf").write_text(text)
            git(root, "add", ".")
            git(root, "commit", "-m", text)

        remote.mkdir()
        git(remote, "init", "-b", "main")
        commit(remote, "original")
        clean, dirty, ignored, ahead = [base / name for name in ("clean", "dirty", "ignored", "ahead")]
        stage = clean / ".clone-stage"
        stage.mkdir(parents=True)
        partial = stage / "partial"
        partial.touch()
        with (clean / ".startup.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            start(clean, ok=False)
            self.assertTrue(partial.exists())
        for host in (clean, dirty, ignored, ahead):
            start(host)
        self.assertFalse(stage.exists())
        (dirty / "library/sheet.pdf").write_text("pending")
        (ignored / "library/.git/info/exclude").write_text("extra.pdf\n")
        (ignored / "library/extra.pdf").write_text("private")
        git(ignored / "library", "check-ignore", "-q", "extra.pdf")
        commit(ahead / "library", "local")
        start(ahead)
        (remote / "extra.pdf").write_text("other")
        commit(remote, "remote")
        start(clean)
        self.assertEqual((clean / "library/sheet.pdf").read_text(), "remote")
        for host in (dirty, ignored, ahead):
            start(host, ok=False)
        self.assertEqual((dirty / "library/sheet.pdf").read_text(), "pending")
        self.assertEqual((ignored / "library/extra.pdf").read_text(), "private")
        self.assertEqual((ahead / "library/sheet.pdf").read_text(), "local")
        remote.rename(base / "offline")
        start(clean, ok=False)
        start(base / "new", ok=False)
        self.assertFalse((base / "new/library").exists())


if __name__ == "__main__":
    unittest.main()
