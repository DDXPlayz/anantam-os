"""One Arthur for every device (ADR-0030): moving the data between computers whole and once, sharing it on the private
network, and a microphone that comes back after sleep but never against the privacy switch."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from app.config import Settings
from app.media.store import MediaStore
from app.process_lock import acquire, lock_path, moved_away
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender
from tools import move_home, share_home

ROOT = Path(__file__).resolve().parents[1]


def quiet(*_a):
    pass


class Moving(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.old, self.new = self.env("old"), self.env("new")
        self.file = self.tmp / "carry" / "arthur.zip"
        self.file.parent.mkdir()

    def env(self, name):
        (self.tmp / name).mkdir()
        return {"AOS_DB_PATH": str(self.tmp / name / "data" / "aos.db"), "DASHBOARD_SECRET": "x" * 20}

    def org(self, env):
        return build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", **env), senders={"telegram": FakeSender()})

    def fill(self):
        data = Path(self.old["AOS_DB_PATH"]).parent
        data.mkdir()
        org = self.org(self.old)
        org.screen_chat.add("dhruva", "hello from the PC", "good evening")
        asset = org.media.add(b"not a picture", "document")
        org.save_state()
        org.journal.db.close()
        (data / "prefs.json").write_text("{}", encoding="utf-8")
        photos = data / "photos"
        (photos / ".studio").mkdir(parents=True, exist_ok=True)
        (photos / "2026").mkdir()
        (photos / "2026" / "a.jpg").write_bytes(b"jpg")
        return data, asset

    def test_everything_arrives_and_the_old_copy_stays_quiet(self):
        data, asset = self.fill()
        move_home.pack(self.file, self.old, say=quiet)
        if os.name != "nt":
            self.assertEqual(self.file.stat().st_mode & 0o077, 0, "only its owner can read the file")
        self.assertIn("another computer", moved_away(self.old["AOS_DB_PATH"]))
        self.assertTrue((data / "aos.db").exists(), "the old data is never deleted")
        move_home.unpack(self.file, self.new, say=quiet)
        org = self.org(self.new)
        self.assertEqual(org.screen_chat.of("dhruva")[0]["text"], "hello from the PC")
        there = Path(org.media.assets[asset.id].path)
        self.assertTrue(there.is_file())
        self.assertIn(str(self.tmp / "new"), str(there.resolve()), "it points at this computer's copy")
        new = Path(self.new["AOS_DB_PATH"]).parent
        self.assertEqual((new / "photos" / "2026" / "a.jpg").read_bytes(), b"jpg")
        self.assertTrue((new / "prefs.json").is_file())
        self.assertIsNone(moved_away(self.new["AOS_DB_PATH"]))
        self.assertEqual(sorted(p.name for p in (self.tmp / "new").iterdir()), ["data"], "nothing left behind")

    def test_the_server_refuses_to_start_on_the_old_computer(self):
        self.fill()
        move_home.pack(self.file, self.old, say=quiet)
        r = subprocess.run([sys.executable, "-m", "app.run"], cwd=ROOT, capture_output=True, text=True, timeout=60,
                           env={**os.environ, **self.old, "AOS_ENV_FILE": str(self.tmp / "none")})
        self.assertEqual(r.returncode, 78, r.stderr)
        self.assertIn("MOVED = 78", (ROOT / "desktop" / "lib" / "logic.js").read_text(encoding="utf-8"))

    def test_not_while_arthur_runs(self):
        self.fill()
        held = acquire(lock_path(self.old["AOS_DB_PATH"]))
        try:
            with self.assertRaisesRegex(move_home.Problem, "running"):
                move_home.pack(self.file, self.old, say=quiet)
        finally:
            held.close()
        self.assertFalse(self.file.exists())
        self.assertIsNone(moved_away(self.old["AOS_DB_PATH"]))

    def test_what_was_there_is_kept(self):
        self.fill()
        move_home.pack(self.file, self.old, say=quiet)
        org = self.org({**self.new, "AOS_DB_PATH": self.made(self.new)})
        org.screen_chat.add("dhruva", "from the Mac", "ok")
        org.save_state()
        org.journal.db.close()
        said = []
        move_home.unpack(self.file, self.new, say=said.append)
        before = next(p for p in (self.tmp / "new").iterdir() if "before" in p.name)
        self.assertTrue(any(str(before) in s for s in said))
        db = sqlite3.connect(before / "db" / "aos.db")
        self.assertIn("from the Mac", "".join(b for (b,) in db.execute("SELECT body FROM records")))
        db.close()

    def made(self, env):
        Path(env["AOS_DB_PATH"]).parent.mkdir(exist_ok=True)
        return env["AOS_DB_PATH"]

    def test_a_damaged_or_foreign_file_changes_nothing(self):
        self.fill()
        move_home.pack(self.file, self.old, say=quiet)
        raw = bytearray(self.file.read_bytes())
        raw[len(raw) // 3] ^= 0xFF
        bad = self.file.with_name("bad.zip")
        bad.write_bytes(raw)
        evil = self.file.with_name("evil.zip")
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("MANIFEST.json", json.dumps({"format": 1, "db": ["aos.db"], "files": 1}))
            z.writestr("files/data/../../../out.txt", "x")
        for f in (bad, evil):
            with self.assertRaises((move_home.Problem, zipfile.BadZipFile)):
                move_home.unpack(f, self.new, say=quiet)
            self.assertFalse(Path(self.new["AOS_DB_PATH"]).exists())
        self.assertFalse((self.tmp / "out.txt").exists())
        self.assertEqual([p.name for p in (self.tmp / "new").iterdir()], ["data"])

    def test_windows_settings_are_pointed_out(self):
        env = {"DASHBOARD_SECRET": "x", "PHOTO_LIBRARY_DIR": r"D:\Anantam Photos", "ORG_NAME": "x"}
        self.assertIn("PHOTO_LIBRARY_DIR", " ".join(move_home.advice(env, windows=False)))
        self.assertEqual(move_home.advice(env, windows=True), [])

    def test_media_saved_on_windows_is_found(self):
        store = MediaStore(self.tmp / "m")
        (store.root / "safe" / "x-blurred.jpg").write_bytes(b"1")
        self.assertEqual(store.here(r"data\media\safe\x-blurred.jpg"), str(store.root / "safe" / "x-blurred.jpg"))
        self.assertEqual(store.here(r"data\media\original\gone.jpg"), r"data\media\original\gone.jpg")
        self.assertEqual(store.here(""), "")


class Sharing(unittest.TestCase):
    STATUS = json.dumps({"BackendState": "Running", "Self": {"DNSName": "my-pc.tail1234.ts.net."}})

    def test_shares_on_the_private_network_only(self):
        calls, said = [], []

        def run(cli, *args, **_k):
            calls.append(args)
            return self.STATUS if args[0] == "status" else ""
        settings = Path(tempfile.mkdtemp()) / "arthur-desktop.json"
        settings.write_text('{"hotkey": "Control+Alt+A"}', encoding="utf-8")
        with mock.patch.multiple(share_home, find_cli=lambda: "ts", run=run, answers=lambda url: True), \
                mock.patch.object(share_home.remember, "__defaults__", (settings,)):
            url = share_home.share(8000, say=said.append)
        self.assertEqual(url, "https://my-pc.tail1234.ts.net")
        self.assertIn(("serve", "--bg", "8000"), calls)
        self.assertFalse(any("funnel" in a for c in calls for a in c), "never the public internet")
        saved = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual((saved["shareUrl"], saved["keepAwake"], saved["hotkey"]), (url, True, "Control+Alt+A"))
        self.assertTrue(any("/mobile" in s for s in said))

    def test_says_what_is_missing(self):
        for status, words in ((json.dumps({"BackendState": "NeedsLogin"}), "sign in"), ("", "sign in"),
                              (json.dumps({"BackendState": "Running", "Self": {}}), "MagicDNS")):
            with self.assertRaisesRegex(share_home.Problem, words):
                share_home.name_of(status)

    def test_https_link_is_passed_on(self):
        late = subprocess.TimeoutExpired("ts", 1, output=b"To enable, visit:\n https://login.tailscale.com/f/serve?node=x\n")
        with mock.patch.object(share_home.subprocess, "run", side_effect=late), \
                self.assertRaisesRegex(share_home.Problem, "login.tailscale.com/f/serve"):
            share_home.run("ts", "serve")


class MicAfterSleep(unittest.TestCase):
    def setUp(self):
        self.opened, self.closed = [], []
        case = self

        class Stream:
            def __init__(self, **_k):
                pass

            def start(self):
                case.opened.append(self)

            def stop(self):
                pass

            def close(self):
                case.closed.append(self)
        sd = types.SimpleNamespace(RawInputStream=Stream, _terminate=quiet, _initialize=quiet)
        p = mock.patch.dict(sys.modules, {"sounddevice": sd})
        p.start()
        self.addCleanup(p.stop)
        from app.desktop.audio import MicSource
        self.mic = MicSource(quiet)
        self.addCleanup(self.mic.stop)

    def test_reopened_when_no_sound_arrives(self):
        self.mic.start()
        self.mic.revive()
        self.assertEqual(len(self.opened), 1, "it was heard a moment ago")
        self.mic._heard -= 60
        self.mic.revive()
        self.assertEqual((len(self.opened), len(self.closed)), (2, 1))
        self.mic._heard -= 60
        self.mic.revive()
        self.assertEqual(len(self.opened), 2, "not again straight away")

    def test_never_against_the_privacy_switch(self):
        self.mic.start()
        self.mic.stop()
        self.mic._heard -= 60
        self.mic.revive()
        self.assertEqual(len(self.opened), 1)
        self.assertFalse(self.mic.running)


class InsideTheMacApp(unittest.TestCase):
    """ADR-0031: the app from the DMG runs the tools with its data outside itself."""

    def run_in(self, home, *args):
        env = dict(os.environ, PYTHONPATH=str(ROOT), AOS_ENV_FILE=str(home / ".env"), PYTHONDONTWRITEBYTECODE="1",
                   ARTHUR_DESKTOP_CONFIG=str(home / "arthur-desktop.json"))
        for k in ("AOS_DB_PATH", "IDENTITY_DB_PATH", "PUBLIC_BASE_URL"):
            env.pop(k, None)
        return subprocess.run([sys.executable, "-m", *args], cwd=home, env=env, capture_output=True, text=True,
                              timeout=120)

    def test_the_sign_in_is_made_in_the_data_folder_and_a_second_founder_is_refused(self):
        home = Path(tempfile.mkdtemp())
        (home / "data").mkdir()
        (home / ".env").write_text("AOS_DB_PATH=data/aos.db\n", encoding="utf-8")
        r = self.run_in(home, "app.identity.admin", "founder", "asha", "Asha Example")
        self.assertIn("/login?invite=", r.stdout)
        db = sqlite3.connect(home / "data" / "identity.sqlite")
        with db:
            db.execute("UPDATE accounts SET status='active', password_hash='x'")
        db.close()
        r = self.run_in(home, "app.identity.admin", "founder", "other", "Other")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already set up", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_sharing_writes_to_the_apps_own_settings(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT), ARTHUR_DESKTOP_CONFIG="/x/arthur-desktop.json")
        r = subprocess.run([sys.executable, "-c", "from tools import share_home; print(share_home.SETTINGS)"],
                           text=True, env=env, capture_output=True)
        self.assertEqual(Path(r.stdout.strip()), Path("/x/arthur-desktop.json"))


if __name__ == "__main__":
    unittest.main()
