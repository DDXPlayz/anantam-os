"""The command center and phone app load a precompiled Tailwind stylesheet (ADR-0009, ADR-0011).

A class added to a page without rebuilding the stylesheet silently does nothing (the brief once showed as one
long line because `whitespace-pre-line` was missing). These tests catch that. Rebuild with the command at the top
of `app/dashboard/vendor/tailwind.config.js` (or `tailwind.mobile.config.js`).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

DASH = Path(__file__).resolve().parents[1] / "app" / "dashboard"

# Classes that are not Tailwind utilities: the html element's mode flag and a JavaScript hook.
NOT_UTILITIES = {"dark", "auth-tab-btn"}


def _escape(token: str) -> str:
    return "".join("\\2c " if c == "," else c if c.isalnum() or c in "-_" else "\\" + c for c in token)


def missing_classes(page: str, stylesheet: str) -> list[str]:
    html = (DASH / page).read_text(encoding="utf-8")
    css = (DASH / "vendor" / stylesheet).read_text(encoding="utf-8")
    own = " ".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    tokens: set[str] = set()
    for m in re.finditer(r'class="([^"]*)"', html):
        plain = re.sub(r"\$\{(?:[^{}]|\{[^{}]*\})*\}", " ", m.group(1))   # leave out ${...} template parts
        tokens.update(t for t in plain.split() if "$" not in t and "{" not in t and "}" not in t)
    return sorted(t for t in tokens - NOT_UTILITIES
                  if "." + _escape(t) not in css and not re.search(r"\." + re.escape(t) + r"(?![\w-])", own))


class StylesheetIsCurrent(unittest.TestCase):
    def test_command_center_classes_are_built(self):
        self.assertEqual(missing_classes("arthur-command-center.html", "tailwind.css"), [])

    def test_mobile_classes_are_built(self):
        self.assertEqual(missing_classes("arthur-mobile.html", "tailwind.mobile.css"), [])

    def test_the_shared_studio_is_built_into_both(self):
        """social-studio.js is used by both pages, and most of its classes are in named strings."""
        text = (DASH / "social-studio.js").read_text(encoding="utf-8")
        tokens = set()
        for m in re.finditer(r"class=\"([^\"]*)\"|const (?:BTN|INPUT|LABEL|HEAD) = '([^']*)'", text):
            plain = re.sub(r"\$\{(?:[^{}]|\{[^{}]*\})*\}", " ", m.group(1) or m.group(2) or "")
            tokens.update(t for t in plain.split() if re.fullmatch(r"[\w:\[\]/.#%-]+", t))
        self.assertGreater(len(tokens), 100)
        pages = {"arthur-command-center.html": "tailwind.css", "arthur-mobile.html": "tailwind.mobile.css"}
        for page, sheet in pages.items():
            css = (DASH / "vendor" / sheet).read_text(encoding="utf-8")
            own = (DASH / page).read_text(encoding="utf-8")
            missing = [t for t in sorted(tokens) if "." + _escape(t) not in css and f".{t}" not in own]
            self.assertEqual(missing, [], sheet)

    def test_the_check_sees_a_missing_class(self):
        self.assertEqual(_escape("md:grid-cols-[1fr_auto]"), "md\\:grid-cols-\\[1fr_auto\\]")
        self.assertEqual(_escape("shadow-[0_0_4px_rgba(1,2,3,0.5)]"),
                         "shadow-\\[0_0_4px_rgba\\(1\\2c 2\\2c 3\\2c 0\\.5\\)\\]")


if __name__ == "__main__":
    unittest.main()
