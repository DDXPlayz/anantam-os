"""The server's front door and its scripts (infra/): which paths Caddy lets through, backups, restore and cron.

Caddy and systemd can't run in CI, so these read the files: every route the app serves must be either opened in
the Caddyfile or deliberately kept closed, and the shell scripts must cover every state store.
"""
from __future__ import annotations

import re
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


if __name__ == "__main__":
    unittest.main()
