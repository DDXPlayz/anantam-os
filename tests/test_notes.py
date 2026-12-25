"""Programme context shared with every department; meeting notes into decisions and backlogs."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.router.adapters import build_router
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

SUMMARY = {"summary": "The team reviewed Instagram and the CSR push.",
           "decisions": ["We will post three times a week"],
           "items": [{"department": "social", "item": "Make the grid more cohesive: one colour per month"},
                     {"department": "outreach", "item": "Pitch Arduino kits to two CSR teams"},
                     {"department": "programme", "item": "Idea: a racing-car challenge between schools"},
                     {"department": "unknown-dept", "item": "Something else"}]}


def build(summary_json=None, env_extra=None):
    def ai(request):
        out = json.dumps(summary_json) if summary_json is not None else "not json"
        return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})
    env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), **(env_extra or {}))
    router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(ai)),
                          claude_lane_active=False)
    tg = FakeSender()
    return build_org(Settings(), env=env, router=router, senders={"telegram": tg}), tg, env


def say(org, chat, text=None, button=None):
    r = org.dispatcher.handle(InboundMessage("telegram", str(chat), text=text or "", button_reply=button))
    org.deliver()
    return r


class TestProgramme(unittest.TestCase):
    def test_programme_read_back_and_shared(self):
        org, tg, env = build()
        self.assertIn("Only the founder", say(org, 200, "programme: we run Arduino racing challenges"))
        r = say(org, 100, "programme: Arduino-based racing-car challenge for grades 6-10, 6 weekly sessions")
        self.assertIn("Reply yes to confirm", r)
        self.assertIn("Every department now uses", say(org, 100, "yes"))
        from app.wiring_growth import org_context
        self.assertIn("Arduino-based racing-car challenge", org_context(org))
        self.assertIn("Arduino-based racing-car challenge",
                      org.strategist.context(datetime.now(timezone.utc)))
        self.assertTrue(any(e.type == "programme.updated" for e in org.events.all()))

    def test_programme_no(self):
        org, tg, _ = build()
        say(org, 100, "programme: something long enough to be a description here")
        self.assertIn("stays as it was", say(org, 100, "no"))
        self.assertIsNone(org.facts.current("org:anantam", "programme"))


class TestNotes(unittest.TestCase):
    def test_notes_to_backlog_and_decisions(self):
        org, tg, env = build(SUMMARY)
        r = say(org, 100, "notes: discussed insta grid, CSR push, and a new racing challenge idea")
        self.assertIn("The team reviewed Instagram", r)
        self.assertIn("other 1, outreach 1, programme 1, social 1", r)
        card = [(t, b) for to, t, b in tg.sent if b and "Decision in the notes" in t][0]
        self.assertIn("three times a week", card[0])
        self.assertIn("Recorded as a decision", say(org, 100, button=card[1][0]))
        self.assertIn("already handled", say(org, 100, button=card[1][0]))   # second tap does nothing
        decisions = [f for f in org.facts.all() if f.kind == "decision" and org.facts.is_current(f.id)]
        self.assertEqual(len(decisions), 1)
        self.assertIn("[social] Make the grid", say(org, 100, "backlog social"))
        ctx = org.strategist.context(datetime.now(timezone.utc))
        self.assertIn("Pitch Arduino kits", ctx)
        self.assertNotIn("racing-car challenge between schools", ctx)    # programme ideas stay with the founder
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        self.assertEqual(len(org2.open_backlog()), 4)

    def test_without_ai_nothing_is_lost(self):
        org, tg, _ = build(None)
        r = say(org, 100, "notes:\n- fix the grid\n- email two CSR teams\n- check the science fair")
        self.assertIn("Sorted by rules", r)
        self.assertEqual({(b.department, b.text) for b in org.open_backlog()},
                         {("social", "Fix the grid"), ("outreach", "Email two CSR teams"),
                          ("opportunities", "Check the science fair")})

    def test_notes_by_voice(self):
        org, tg, _ = build(SUMMARY)
        msg = InboundMessage("telegram", "100", text="meeting notes: we talked about the grid and CSR")
        msg.heard = msg.text
        self.assertTrue(org.dispatcher.handle(msg).startswith('Heard: "meeting notes'))


if __name__ == "__main__":
    unittest.main()
