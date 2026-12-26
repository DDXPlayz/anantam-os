"""Stage 2 of the v1 plan: the founder's whole morning script, played start to finish on the dashboard talk panel.

1. "Arthur, good morning": the brief, with real lead work in it.
2. "What's my review?": approvals one by one.
3. "How is sponsorship going? How many leads?": the funnel in words, from real data.
4. "I'm free Thursday after 5": a drafted reply to the lead who wants a call; approved in the review; their pick
   becomes a meeting with an invite.
5. "I'm away until ...": away mode (only where the away-mode branch is merged).

If any step silently breaks, this test fails. The AI is a fake; everything else is the real organisation.
"""
import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone

import httpx

from app.api.main import AppState, Secrets
from app.dashboard.talk import Talk
from app.departments.outreach import Stage
from tests.test_growth import FakeIMAP, FakeSMTP, fake_ai, mail
from tests.test_reply_sorting import TestReplySorting

AWAY = importlib.util.find_spec("app.pa.away") is not None


class MorningScript(TestReplySorting):
    def build(self):
        self.prompts: list[str] = []

        def ai(request):
            body = json.loads(request.content)
            self.prompts.append("\n".join(str(m.get("content", "")) for m in body.get("messages", [])))
            return fake_ai(request)
        from app.config import Settings
        from app.router.adapters import build_router
        from app.wiring import build_org
        router = build_router(Settings(), env=self.env, client=httpx.Client(transport=httpx.MockTransport(ai)),
                              claude_lane_active=False)
        org = build_org(Settings(), env=self.env, router=router, senders={"telegram": self.tg})
        org.outreach.smtp.smtp_factory = FakeSMTP
        org.outreach.imap.imap_factory = FakeIMAP
        return org

    def talk(self, text):
        j = self.panel.handle(self.state, "dhruva", text)
        return "\n".join(j["messages"]), j

    def test_the_whole_script(self):
        self.replies()                                           # overnight: five leads answered
        self.state = AppState(Secrets(None, None, None), self.org.dispatcher, outbox=self.org.outbox, org=self.org)
        self.panel = Talk()

        # 1. Good morning: the brief carries the calls, the replies and the funnel; nothing is copied to chat.
        chat_before = len(self.tg.sent)
        said, _ = self.talk("Arthur, good morning")
        self.assertIn("Acme Foundation wants a call: tell me when you're free", said)
        self.assertIn("5 new replies to outreach (2 declined, 1 wants a call, 1 has a question, 1 interested)", said)
        self.assertIn("Sponsorship: 5 sent, 5 replied, 2 declined, 3 in conversation, 2 promising", said)
        self.assertNotIn("Email for email", said)
        self.assertEqual(len(self.tg.sent), chat_before)

        # 2. The review: nothing waits yet, and it says so rather than inventing items.
        said, j = self.talk("Arthur, what's my review?")
        self.assertIn("Nothing else is waiting", said)
        self.talk("stop")

        # 3. Sponsorship: the AI answers from the real funnel and promising leads, never from the leads' words.
        self.prompts.clear()
        _, j = self.talk("Arthur, how is sponsorship going? How many leads?")
        asked = "\n".join(self.prompts)
        self.assertIn("Sponsorship: 5 sent, 5 replied, 2 declined, 3 in conversation, 2 promising", asked)
        self.assertIn("Acme Foundation (sponsorship, wants a call)", asked)
        self.assertNotIn("Yes, happy to talk", asked)
        self.assertEqual(j["panel"]["title"], "Pipeline")

        # 4. Schedule the call: a drafted reply, held until approved in the review.
        sent_before = len(FakeSMTP.sent)
        said, _ = self.talk("Arthur, I'm free Thursday after 5")
        self.assertIn("Drafted a reply to Acme Foundation", said)
        self.assertEqual(len(FakeSMTP.sent), sent_before)
        said, j = self.talk("Arthur, what's my review?")
        self.assertIn("1 waiting. Email:", said)
        self.assertIn("proposing a call", said)
        self.talk("approved")
        m = FakeSMTP.sent[-1]
        self.assertEqual(m["To"], "csr@acme.example.org")
        self.assertTrue(m["Subject"].startswith("Re: "))
        acme = self.lead("csr@acme.example.org")
        self.assertEqual(len(acme.proposed_slots), 2)
        FakeIMAP.inbox = [mail("csr@acme.example.org", "Re: call", "Thursday at 5 works, see you then.")]
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        self.assertEqual(acme.stage, Stage.MEETING)
        said, _ = self.talk("calls")
        self.assertIn("Acme Foundation", said)

        # 5. Away mode.
        if not AWAY:
            self.skipTest("away mode lives on its own branch (PR 3); steps 1 to 4 passed")
        back = (datetime.now(timezone.utc) + timedelta(days=4)).strftime("%d/%m")
        said, _ = self.talk(f"Arthur, I'm away until {back}")
        self.assertIn("Away mode is on until", said)
        said, _ = self.talk("Arthur, I'm back")
        self.assertIn("Away mode is off", said)


del TestReplySorting

if __name__ == "__main__":
    unittest.main()
