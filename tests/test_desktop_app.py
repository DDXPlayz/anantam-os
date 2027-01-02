"""The desktop tray app's pieces that run in CI (ADR-0014): its logic in Node, the notch page, the setup script.

Electron itself needs a screen and the founder's PC; tests/e2e/notch_flow.js drives the notch against the real
server, and the app was started under a virtual screen when it was built. Node tests are skipped without Node.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.mobile import MANIFEST

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"


class DesktopLogicTests(unittest.TestCase):
    @unittest.skipIf(shutil.which("node") is None, "Node is not installed")
    def test_node_logic(self):
        r = subprocess.run(["node", "--test", "test/logic.test.js"], cwd=DESKTOP, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_bridge_is_narrow(self):
        pre = (DESKTOP / "preload.js").read_text(encoding="utf-8")
        self.assertIn("contextBridge", pre)
        self.assertNotIn("require('fs')", pre)
        main = (DESKTOP / "main.js").read_text(encoding="utf-8")
        self.assertIn("contextIsolation: true", main)
        self.assertNotIn("nodeIntegration: true", main)
        self.assertIn("fromApp(e)", main, "IPC answers only the app's own notch page")

    def test_example_settings_are_valid(self):
        cfg = json.loads((DESKTOP / "arthur-desktop.example.json").read_text(encoding="utf-8"))
        self.assertTrue(cfg["aosUrl"].startswith("http://127.0.0.1"))
        self.assertLess(cfg["wake"]["confirm_at"], cfg["wake"]["act_at"])
        self.assertTrue(cfg["wake"]["mic_on"])

    def test_setup_keeps_to_the_repo_folder(self):
        ps = (ROOT / "scripts" / "desktop" / "setup-arthur-desktop.ps1").read_text(encoding="utf-8")
        for var in ("npm_config_cache", "ELECTRON_CACHE", "PIP_CACHE_DIR"):
            self.assertIn(var, ps, "download caches go on D:, inside the repo")
        self.assertNotIn("??", ps, "Windows PowerShell 5.1 has no ?? operator")
        self.assertIn("UTF8Encoding($false)", ps, "settings file without a BOM")
        self.assertIn(r"node_modules\electron\install.js", ps, "npm install alone no longer fetches Electron")
        self.assertIn("ExecutionPolicy Bypass", (ROOT / "scripts" / "desktop" / "Install-Arthur.cmd").read_text())


class MacSetupTests(unittest.TestCase):
    """The parts that can be checked anywhere; .github/workflows/mac.yml runs the setup and the app on a real Mac."""
    FOLDER = ROOT / "scripts" / "desktop"

    def test_scripts_parse_and_can_be_double_clicked(self):
        for name in ("Install-Arthur.command", "setup-arthur-mac.sh"):
            data = (self.FOLDER / name).read_bytes()
            self.assertTrue(data.startswith(b"#!/bin/bash\n"), "macOS needs Unix line ends")
            if shutil.which("bash") and shutil.which("git"):
                r = subprocess.run(["bash", "-n"], input=data, capture_output=True, timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr)
                mode = subprocess.run(["git", "ls-files", "-s", f"scripts/desktop/{name}"], cwd=ROOT,
                                      capture_output=True, text=True, timeout=30).stdout
                self.assertTrue(not mode or mode.startswith("100755"), "a double-click needs the executable bit")

    def test_asks_for_the_microphone_as_arthur(self):
        sh = (self.FOLDER / "setup-arthur-mac.sh").read_text(encoding="utf-8")
        for want in ("NSMicrophoneUsageDescription", "org.anantam.arthur", "codesign", "shasum -a 256 -c"):
            self.assertIn(want, sh)
        self.assertNotIn("sudo ", sh, "no admin password")
        main = (DESKTOP / "main.js").read_text(encoding="utf-8")
        self.assertIn("askForMediaAccess('microphone')", main)

    def test_connect_window_is_closed_off(self):
        html = (DESKTOP / "connect.html").read_text(encoding="utf-8")
        self.assertIn("default-src 'none'", html)
        self.assertIn("fromConnect(e)", (DESKTOP / "main.js").read_text(encoding="utf-8"))


class NotchPageTests(unittest.TestCase):
    def setUp(self):
        from app.api.desktop import build_desktop_router
        from fastapi import FastAPI
        app = FastAPI()
        app.include_router(build_desktop_router())
        self.client = TestClient(app)

    def test_served_with_the_page_policy(self):
        r = self.client.get("/api/v1/desktop/notch")
        self.assertEqual(r.status_code, 200)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertIn("no-store", r.headers["cache-control"])
        self.assertIn("window.arthurDesktop", r.text)

    def test_uses_existing_paths_only(self):
        html = self.client.get("/api/v1/desktop/notch").text
        self.assertIn("/dashboard/talk/voice", html)
        self.assertIn("/api/v1/live/voice/speak", html)
        self.assertNotIn("http://", html.replace("https?://", ""), "nothing from outside sites")


class PhoneShortcutTests(unittest.TestCase):
    def test_manifest_shortcuts(self):
        urls = [s["url"] for s in MANIFEST["shortcuts"]]
        self.assertEqual(urls, ["/api/v1/mobile/?talk=1", "/api/v1/mobile/?tab=approvals"])


if __name__ == "__main__":
    unittest.main()
