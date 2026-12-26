"""One Arthur server per database (app/process_lock.py), and Telegram polling that won't fight another copy."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import run
from app.process_lock import AlreadyRunning, acquire, lock_path

ROOT = Path(__file__).resolve().parents[1]


class ProcessLockTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(tempfile.mkdtemp()) / "data" / "aos.db"

    def test_lock_sits_next_to_the_database(self):
        self.assertEqual(lock_path(self.db), self.db.with_name("aos.db.lock"))

    def test_second_server_is_refused_until_the_first_stops(self):
        held = acquire(lock_path(self.db))
        try:
            code = ("import sys; from app.process_lock import acquire, AlreadyRunning\n"
                    "try:\n    acquire(sys.argv[1])\nexcept AlreadyRunning as e:\n    print(e); sys.exit(3)\n")
            r = subprocess.run([sys.executable, "-c", code, str(lock_path(self.db))], cwd=ROOT, capture_output=True,
                               text=True, timeout=60)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn(f"pid {os.getpid()}", r.stdout)
        finally:
            held.close()
        acquire(lock_path(self.db)).close()          # free again once the first one is gone

    def test_app_run_stops_before_starting_a_second_copy(self):
        held = acquire(lock_path(self.db))
        try:
            env = {"AOS_DB_PATH": str(self.db), "AOS_ENV_FILE": str(self.db.with_name("none.env"))}
            with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(SystemExit) as stop:
                run.main()
            self.assertIn("already running", str(stop.exception))
        finally:
            held.close()

    def test_in_process_second_lock_is_refused(self):
        held = acquire(lock_path(self.db))
        try:
            with self.assertRaises(AlreadyRunning):
                acquire(lock_path(self.db))
        finally:
            held.close()


if __name__ == "__main__":
    unittest.main()
