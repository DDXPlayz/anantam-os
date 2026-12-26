"""GET /health: the database opens and the scheduler loop is still ticking (app/api/health.py)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.api.health import Beat, check


class HealthCheckTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(tempfile.mkdtemp()) / "aos.db"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE t(x)")
        con.commit()
        con.close()
        self.env = {"AOS_DB_PATH": str(self.db)}

    def test_healthy(self):
        beat = Beat()
        beat.start(now=0)
        beat.tick(now=10)
        self.assertEqual(check(beat, self.env, now=70), (200, {"ok": True, "last_tick_s": 60}))

    def test_no_database_or_no_loop_is_fine(self):
        self.assertEqual(check(Beat(), {}, now=1e6), (200, {"ok": True}))
        self.assertEqual(check(None, {"AOS_DB_PATH": ":memory:"}), (200, {"ok": True}))

    def test_database_that_wont_open(self):
        code, body = check(None, {"AOS_DB_PATH": str(self.db.with_name("missing.db"))})
        self.assertEqual(code, 503)
        self.assertFalse(body["ok"])
        self.assertTrue(body["problems"][0].startswith("database:"))
        self.assertNotIn(str(self.db.parent), str(body), "no paths in a public answer")

    def test_not_a_database(self):
        self.db.write_bytes(b"not sqlite at all, just text" * 10)
        self.assertEqual(check(None, self.env)[0], 503)

    def test_scheduler_gone_quiet(self):
        beat = Beat()
        beat.start(now=0)
        beat.tick(now=10)
        code, body = check(beat, self.env, now=400)
        self.assertEqual(code, 503)
        self.assertIn("scheduler: last tick 390 s ago", body["problems"])
        self.assertEqual(check(beat, dict(self.env, HEALTH_STALE_SECONDS="600"), now=400)[0], 200)

    def test_first_tick_gets_a_grace_period(self):
        beat = Beat()
        beat.start(now=0)
        self.assertEqual(check(beat, self.env, now=30)[0], 200, "deploy's 60 s health wait passes while starting")
        code, body = check(beat, self.env, now=301)
        self.assertEqual(code, 503)
        self.assertIn("scheduler: no tick since start-up", body["problems"])

    def test_bad_setting_falls_back(self):
        beat = Beat()
        beat.start(now=0)
        beat.tick(now=0)
        self.assertEqual(check(beat, dict(self.env, HEALTH_STALE_SECONDS="soon"), now=100)[0], 200)


if __name__ == "__main__":
    unittest.main()
