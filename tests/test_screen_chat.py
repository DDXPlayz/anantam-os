"""One conversation on every device (ADR-0030): what is said on one screen shows on the person's others, once, after a
restart too; nobody else sees it; pages stay where they were read; an erasure cleans it."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from app.config import Settings
from app.pa.screen_chat import KEEP, ScreenChat, recorded
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_talk import TalkBase

PAGES = ("arthur-command-center.html", "arthur-mobile.html")


def shared_code(name: str) -> str:
    html = (Path(__file__).resolve().parents[1] / "app" / "dashboard" / name).read_text(encoding="utf-8")
    return re.search(r"// --- the same conversation.*?// --- end of the shared conversation code", html, re.S).group(0)


class OnEveryScreen(TalkBase):
    def chat(self):
        return self.c.get("/api/v1/live/state").json()["chat"]

    def test_what_one_device_says_the_others_get(self):
        before = self.state.pulse.version
        j = self.say("what is waiting for me?", mid="u-0123456789abcdef")
        kept = self.chat()
        self.assertEqual([m["role"] for m in kept], ["user", "arthur"])
        self.assertEqual(kept[0]["id"], "u-0123456789abcdef", "the sending screen recognises its own message")
        self.assertEqual(kept[1]["text"], "\n\n".join(j["messages"]))
        self.assertEqual(j["chat"], [m["id"] for m in kept])
        self.assertGreater(self.state.pulse.version, before, "the event stream tells the other devices")

    def test_a_repeated_or_odd_id_is_replaced(self):
        self.say("hello", mid="u-0123456789abcdef", source="voice")
        self.assertEqual(self.chat()[0]["source"], "voice")
        self.say("hello again", mid="u-0123456789abcdef")
        self.say("and again", mid="<script>")
        ids = [m["id"] for m in self.chat()]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("<script>", ids)

    def test_a_page_is_not_kept(self):
        out = recorded(self.state, "dhruva", "Read this page: a.pdf", "page", "", "Read on the other device.",
                       lambda: {"messages": ["PRIVATE WORDS"]})
        self.assertEqual(out["messages"], ["PRIVATE WORDS"], "the device that sent it still shows them")
        self.assertNotIn("PRIVATE WORDS", json.dumps(self.org.screen_chat.of("dhruva")))

    def test_only_the_persons_own(self):
        self.org.screen_chat.add("someone-else", "a secret", "noted")
        self.assertNotIn("a secret", json.dumps(self.chat()))


class Kept(unittest.TestCase):
    def test_survives_a_restart(self):
        db = os.path.join(tempfile.mkdtemp(), "a.db")

        def org():
            return build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=db),
                             senders={"telegram": FakeSender()})
        first = org()
        first.screen_chat.add("dhruva", "one\ntwo", "a\n\nb")
        first.save_state()
        first.journal.db.close()
        self.assertEqual([m["text"] for m in org().screen_chat.of("dhruva")], ["one\ntwo", "a\n\nb"])

    def test_bounded(self):
        c = ScreenChat()
        for i in range(KEEP):
            c.add("p", f"q{i}", "r")
        self.assertEqual(len(c.of("p")), KEEP)

    def test_erasure_reaches_it(self):
        from app.wiring_erasure import clean
        c = ScreenChat()
        c.add("p", "Riya came today", "Noted: Riya")
        c.redact(lambda v: clean(v, re.compile("Riya")))
        self.assertNotIn("Riya", json.dumps(c.of("p")))


class PageCode(unittest.TestCase):
    def test_both_pages_share_it(self):
        self.assertEqual(shared_code(PAGES[0]), shared_code(PAGES[1]))

    @unittest.skipIf(shutil.which("node") is None, "Node is not installed")
    def test_merge(self):
        js = shared_code(PAGES[0]) + """
        const at = new Date().toISOString(), S = (id, role) => ({ id, role, at, text: id });
        let shown = [{ local: true, after: '', id: 'm-brief', text: 'brief' }];
        shown.push(localMessage(shown, { id: 'u-1', text: 'hi' }));
        const waiting = mergeChat([], shown).map(m => m.id);
        shown = mergeChat([S('u-1', 'user'), S('a-1', 'arthur')], shown);      // the live update came first
        const once = shown.map(m => m.id);
        shown.push(localMessage(shown, { id: 'a-err', text: 'failed' }));
        const later = mergeChat([S('u-1'), S('a-1'), S('u-2')], shown).map(m => m.id);
        const trimmed = mergeChat([S('u-2')], shown).map(m => m.id);
        console.log(JSON.stringify([waiting, once, later, trimmed, quietChat([]), quietChat([S('x')])]));"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [
            ["m-brief", "u-1"], ["m-brief", "u-1", "a-1"], ["m-brief", "u-1", "a-1", "a-err", "u-2"],
            ["m-brief", "a-err", "u-2"], True, False])


if __name__ == "__main__":
    unittest.main()
