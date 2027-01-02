import contextlib
import io
import os
import unittest
from unittest import mock

from app.router.policy import CallResult
from tools import ready


def row(provider, ok, seconds=0.5, note=""):
    return {"provider": provider, "ok": ok, "seconds": seconds, "note": note}


class Router:
    def __init__(self, out):
        self.out, self.sent = out, None

    def call(self, cap, sensitivity, payload, **kw):
        self.sent = (cap, payload)
        return self.out


class Pack:
    def __init__(self, installed=True, chrome=True):
        self.installed, self.chrome = installed, chrome

    def browser(self):
        return self.chrome

    def version(self):
        return "2.3.0"


class ReadyTest(unittest.TestCase):
    def check(self, rows, *, heard=True, claude=None, pack=None):
        router = Router(CallResult("groq-whisper", "whisper", "") if heard else None)
        got = ready.check({}, router=router, rows=lambda env: rows, pipeline=pack or Pack(),
                          claude_row=lambda: claude or row("claude_lane", True))
        return {name: (ok, says) for name, ok, says in got}, router

    def test_all_up(self):
        rows = [row("groq", True), row("groq", True), row("gemini", False), row("mistral", False, None)]
        got, router = self.check(rows)
        self.assertTrue(all(ok for ok, _ in got.values()), got)
        self.assertEqual(got["Conversation"][1], "Groq answered. No answer from Gemini.")
        self.assertEqual(router.sent[0], "transcribe")
        self.assertTrue(router.sent[1]["audio"].startswith(b"RIFF"))

    def test_each_gap_says_what_to_do(self):
        got, _ = self.check([row("groq", False, None)], heard=False, pack=Pack(installed=False),
                            claude=row("claude_lane", False, None, "ProviderError: not logged in"))
        self.assertFalse(any(ok for ok, _ in got.values()), got)
        self.assertIn("Add a free Groq key", got["Conversation"][1])
        self.assertIn("/login", got["Writing with Claude"][1])
        self.assertIn("plain cover", got["Drawing posts"][1])
        got, _ = self.check([row("groq", False)], pack=Pack(chrome=False),
                            claude=row("claude_lane", False, 1, "ClaudeLaneLimit: the plan's usage limit"))
        self.assertIn("Check the key", got["Conversation"][1])
        self.assertIn("usage limit", got["Writing with Claude"][1])
        self.assertIn("Chrome", got["Drawing posts"][1])

    def test_one_broken_part_does_not_hide_the_others(self):
        def broken(env):
            raise RuntimeError("gsk_SECRET")
        got = ready.check({}, claude=False, router=Router(CallResult("r", "m", "")), rows=broken, pipeline=Pack())
        self.assertEqual([ok for _, ok, _ in got], [False, True, True])
        self.assertNotIn("SECRET", str(got))

    def test_exit_code_is_about_talking_and_hearing(self):
        for hears, code in ((True, 0), (False, 1)):
            lines = [("Conversation", True, "x"), ("Understanding speech", hears, "x"), ("Drawing posts", False, "x")]
            with (mock.patch.object(ready, "check", return_value=lines), mock.patch.dict(os.environ),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(ready.main([]), code)
            self.assertIn("NOT YET  Drawing posts", out.getvalue())


if __name__ == "__main__":
    unittest.main()
