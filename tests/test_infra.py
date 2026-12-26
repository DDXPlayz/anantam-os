"""The server's front door and its scripts (infra/): which paths Caddy lets through, backups, restore and cron.

Caddy and systemd can't run in CI, so these read the files: every route the app serves must be either opened in
the Caddyfile or deliberately kept closed, and the shell scripts must cover every state store.
"""
from __future__ import annotations

import gzip
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"
CADDY = (INFRA / "Caddyfile").read_text(encoding="utf-8")

# Routes the app serves that must stay closed to the internet. Keep short; say why.
CLOSED: set[str] = set()


def open_paths() -> list[str]:
    m = re.search(r"^\s*@open path (.+)$", CADDY, re.M)
    if m is None:
        raise AssertionError("no '@open path' line in infra/Caddyfile")
    return m.group(1).split()


def caddy_matches(pattern: str, path: str) -> bool:
    """Caddy's path matcher as used here: exact, or a trailing * that matches any rest (including none)."""
    if pattern.endswith("*"):
        return path.startswith(pattern[:-1])
    return path == pattern


def is_open(path: str) -> bool:
    return any(caddy_matches(p, path) for p in open_paths())


def app_routes() -> list[str]:
    """Every literal route in app/api, with its router prefix and {params} filled in."""
    routes = []
    for f in sorted((ROOT / "app" / "api").glob("*.py")):
        src = f.read_text(encoding="utf-8")
        prefix = ""
        m = re.search(r'APIRouter\(prefix="([^"]+)"', src)
        if m:
            prefix = m.group(1)
        base = re.search(r'^BASE = "([^"]+)"', src, re.M)
        for verb_path in re.findall(r'@(?:app|router)\.(?:get|post|put|patch|delete)\(\s*(BASE \+ )?"([^"]*)"', src):
            via_base, p = verb_path
            full = prefix + (base.group(1) if via_base and base else "") + p
            routes.append(re.sub(r"\{[^}]+\}", "x", full) or "/")
    return routes


class CaddyTests(unittest.TestCase):
    def test_everything_the_ui_needs_is_open(self):
        for path in ["/", "/health", "/login", "/login/auth-kit.js", "/login/vendor/x.js", "/api/v1/auth/status",
                     "/api/v1/auth/invite/abc", "/api/v1/auth/password", "/api/v1/ui", "/api/v1/ui/vendor/fonts.css",
                     "/api/v1/live/state", "/api/v1/live/events", "/api/v1/live/voice/speak", "/api/v1/studio/upload",
                     "/api/v1/studio/overview", "/mobile", "/api/v1/mobile", "/api/v1/mobile/",
                     "/api/v1/mobile/sw.js", "/api/v1/desktop/notch", "/api/v1/approvals/r1/action",
                     "/api/v1/social/posts", "/api/v1/autonomy/lanes/l1", "/api/v1/team/members",
                     "/dashboard", "/dashboard/login", "/dashboard/talk/voice", "/m/abc", "/webhooks/telegram",
                     "/lane/next"]:
            self.assertTrue(is_open(path), path)

    def test_every_app_route_is_open_or_listed_closed(self):
        routes = app_routes()
        self.assertGreater(len(routes), 80, "the route scan found too few routes: check the regex")
        missing = sorted({r for r in routes if not is_open(r) and r not in CLOSED})
        self.assertEqual(missing, [], "open these in infra/Caddyfile or add them to CLOSED with a reason")

    def test_internal_paths_stay_closed(self):
        for path in ["/openapi.json", "/docs", "/redoc", "/api/v1", "/api/v1/", "/api/v1/other", "/admin",
                     "/events", "/.env"]:
            self.assertFalse(is_open(path), path)

    def test_body_size_is_limited(self):
        sizes = re.findall(r"max_size (\S+)", CADDY)
        self.assertIn("25MB", sizes)
        self.assertIn("8GB", sizes, "studio zip drops are up to 8 GB")
        self.assertRegex(CADDY, r"@upload path /api/v1/studio/upload\n")
        self.assertLess(CADDY.index("handle @upload"), CADDY.index("handle @open"),
                        "the upload limit must be matched before the general one")
        self.assertIn("respond 404", CADDY)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.backup = (INFRA / "backup.sh").read_text(encoding="utf-8")
        self.restore = (INFRA / "restore.sh").read_text(encoding="utf-8")
        self.deploy = (INFRA / "deploy.sh").read_text(encoding="utf-8")
        self.setup = (INFRA / "setup-server.sh").read_text(encoding="utf-8")

    def test_every_store_is_backed_up(self):
        for what in ["aos.db", "identity.sqlite", "STUDIO_DB_PATH", "AOS_MEDIA_DIR", "PHOTO_LIBRARY_DIR"]:
            self.assertIn(what, self.backup, what)
        self.assertIn("src.backup(dst)", self.backup, "databases are copied with SQLite's online backup")
        self.assertIn("BACKUP_REMOTE", self.backup)
        self.assertIn("rclone", self.backup)
        self.assertIn("on-server only", self.backup)

    def test_deploy_backs_up_through_the_same_script(self):
        self.assertIn("backup.sh", self.deploy)

    def test_restore_is_safe(self):
        for step in ["systemctl stop", "systemctl start", "/health", "pre-restore"]:
            self.assertIn(step, self.restore, step)

    def test_cron_runs_at_india_time(self):
        self.assertIn('BACKUP_AT="47 21"', self.setup, "21:47 UTC is 03:17 in India")
        self.assertIn("$BACKUP_AT * * * aos /usr/local/bin/aos-backup", self.setup)
        self.assertIn("aos-restore", self.setup)

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_scripts_parse(self):
        for name in ["backup.sh", "restore.sh", "deploy.sh", "setup-server.sh"]:
            r = subprocess.run(["bash", "-n", str(INFRA / name)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, name + r.stderr)


@unittest.skipIf(shutil.which("bash") is None or shutil.which("rsync") is None or shutil.which("curl") is None,
                 "bash, rsync and curl are needed")
class BackupRestoreRunTests(unittest.TestCase):
    """backup.sh then restore.sh against a throwaway data folder (systemd and the aos user stood in for)."""

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            (data / "photos" / ".studio").mkdir(parents=True)
            (data / "media").mkdir()
            (data / ".config" / "rclone").mkdir(parents=True)
            for db in ["aos.db", "identity.sqlite", "photos/.studio/library.db"]:
                c = sqlite3.connect(data / db)
                c.execute("CREATE TABLE t(x)")
                c.execute("INSERT INTO t VALUES ('before')")
                c.commit()
                c.close()
            (data / "media" / "a.jpg").write_text("img")
            (data / ".config" / "rclone" / "rclone.conf").write_text("secret")
            env_file = Path(tmp) / "aos.env"
            env_file.write_text(f'AOS_DB_PATH="{data / "aos.db"}"\n')
            env = dict(os.environ, AOS_ENV_FILE=str(env_file), DATA_DIR=str(data), AOS_PYTHON=sys.executable)
            run = subprocess.run(["bash", str(INFRA / "backup.sh")], env=env, capture_output=True, text=True,
                                 timeout=120)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("on-server only", run.stdout)
            (set_dir,) = [p for p in (data / "backups").iterdir() if p.name.endswith("-nightly")]
            self.assertEqual(sorted(p.name for p in (set_dir / "db").iterdir()),
                             ["aos.db.gz", "identity.sqlite.gz", "library.db.gz"])
            self.assertTrue(gzip.decompress((set_dir / "db" / "identity.sqlite.gz").read_bytes()).startswith(
                b"SQLite format 3"))
            self.assertTrue((set_dir / "files" / "data" / "media" / "a.jpg").is_file())
            self.assertFalse((set_dir / "files" / "data" / ".config").exists(), "rclone credentials stay out")
            self.assertFalse((set_dir / "files" / "data" / "backups").exists())

            c = sqlite3.connect(data / "aos.db")
            c.execute("UPDATE t SET x='after'")
            c.commit()
            c.close()
            (data / "media" / "a.jpg").unlink()
            ids = f"{os.getuid()}:{os.getgid()}"
            env.update(AOS_STOP="true", AOS_START="true", AOS_OWNER=ids, HEALTH_URL=f"file://{env_file}",
                       AOS_BACKUP=f"bash {INFRA / 'backup.sh'}")
            run = subprocess.run(["bash", str(INFRA / "restore.sh"), set_dir.name, "--yes"], env=env,
                                 capture_output=True, text=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            c = sqlite3.connect(data / "aos.db")
            self.assertEqual(c.execute("SELECT x FROM t").fetchone()[0], "before")
            c.close()
            self.assertTrue((data / "media" / "a.jpg").is_file())
            self.assertTrue(any(p.name.endswith("-pre-restore") for p in (data / "backups").iterdir()))


if __name__ == "__main__":
    unittest.main()
