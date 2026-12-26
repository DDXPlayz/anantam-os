"""The account console (app/identity/admin.py) reads the server's secret file, as the server does."""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.envfile import load_server_env
from app.identity import admin


class ServerEnvTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.server = self.dir / "aos.env"
        self.server.write_text("AOS_DB_PATH=/srv/aos.db\nPUBLIC_BASE_URL=https://os.example.org\n")

    def test_server_file_is_read(self):
        env: dict = {}
        self.assertEqual(load_server_env(env, str(self.server)), 2)
        self.assertEqual(env["AOS_DB_PATH"], "/srv/aos.db")

    def test_explicit_file_wins_and_files_never_mix(self):
        own = self.dir / "own.env"
        own.write_text("AOS_DB_PATH=/own/aos.db\n")
        env = {"AOS_ENV_FILE": str(own)}
        load_server_env(env, str(self.server))
        self.assertEqual(env["AOS_DB_PATH"], "/own/aos.db")
        self.assertNotIn("PUBLIC_BASE_URL", env)

    def test_values_already_set_win(self):
        env = {"AOS_DB_PATH": "/already"}
        load_server_env(env, str(self.server))
        self.assertEqual(env["AOS_DB_PATH"], "/already")

    def test_pc_falls_back_to_dot_env(self):
        cwd = os.getcwd()
        try:
            os.chdir(self.dir)
            (self.dir / ".env").write_text("AOS_DB_PATH=data/aos.db\n")
            env: dict = {}
            load_server_env(env, str(self.dir / "missing.env"))
            self.assertEqual(env["AOS_DB_PATH"], "data/aos.db")
        finally:
            os.chdir(cwd)

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "root can read any file")
    def test_unreadable_server_file_says_so(self):
        self.server.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                load_server_env({}, str(self.server))
            with self.assertRaises(SystemExit) as stop:
                admin._load_settings({}, str(self.server))
            self.assertIn("sudo -u aos", str(stop.exception))
        finally:
            self.server.chmod(0o600)


class AdminTests(unittest.TestCase):
    def test_founder_link_uses_the_server_settings(self):
        tmp = Path(tempfile.mkdtemp())
        server = tmp / "aos.env"
        server.write_text(f"AOS_DB_PATH={tmp / 'aos.db'}\nPUBLIC_BASE_URL=https://os.example.org/\n")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(admin, "SERVER_ENV_FILE", str(server)), \
                contextlib.redirect_stdout(out):
            self.assertEqual(admin.main(["founder", "dhruva", "Dhruva"]), 0)
        self.assertRegex(out.getvalue(), r"https://os\.example\.org/login\?invite=\S+")
        self.assertTrue((tmp / "identity.sqlite").is_file(), "accounts next to the main database, as the server")

    def test_no_settings_is_a_clear_stop(self):
        tmp = Path(tempfile.mkdtemp())
        cwd = os.getcwd()
        try:
            os.chdir(tmp)
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(admin, "SERVER_ENV_FILE", str(tmp / "missing.env")):
                with self.assertRaises(SystemExit) as stop:
                    admin.main(["audit"])
            self.assertIn("AOS_DB_PATH", str(stop.exception))
        finally:
            os.chdir(cwd)

    def test_identity_path_matches_the_server(self):
        self.assertEqual(admin.identity_path({"AOS_DB_PATH": "/var/lib/anantam/aos.db"}),
                         "/var/lib/anantam/identity.sqlite")
        self.assertEqual(admin.identity_path({"IDENTITY_DB_PATH": "/x.sqlite", "AOS_DB_PATH": "/y"}), "/x.sqlite")
        self.assertIsNone(admin.identity_path({}))


if __name__ == "__main__":
    unittest.main()
