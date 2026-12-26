"""The PA answers from real status, researches honestly, files instructions and ideas, and explains itself."""
import json
import os
import tempfile
import unittest

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.router.adapters import build_router
from app.wiring import build_org
from app.wiring_brain import org_status
from tests.test_e2e_loop import ENV, FakeSender


def build(answer_fn=None, keys=True):
    seen = []

    def ai(request):
        body = json.loads(request.content)
        seen.append(body)
        system = body["messages"][0]["content"]
        if "Which department" in system:
            out = "Outreach."
        elif "personal assistant" in system:
            out = answer_fn(body["messages"][-1]["content"]) if answer_fn else "You have 1 session confirmed."
        elif "research request" in system:
            out = "- Atal Tinkering Labs fund school makerspaces."
        else:
            out = "ok"
        return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})
    env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    if not keys:
        env["GROQ_API_KEY"] = ""
    router = build_router(Settings(), env=env, client=httpx.Client(transport=httpx.MockTransport(ai)),
                          claude_lane_active=False)
    org = build_org(Settings(), env=env, router=router, senders={"telegram": FakeSender()})
    return org, seen


def say(org, text, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text))


class TestBrain(unittest.TestCase):
    def test_question_answered_from_status(self):
        org, seen = build(lambda status: "Students reached: " + status.split("students reached (sum of confirmed "
                                                                             "counts): ")[1].split("\n")[0])
        say(org, "session done, 33 students")
        say(org, "yes")
        self.assertEqual(say(org, "what share of our goal is that, given students so far?"),
                         "Students reached: 33")
        status = seen[-1]["messages"][-1]["content"]            # this turn's message; earlier turns come before it
        self.assertIn("Approvals waiting: 1", status)

    def test_question_without_ai_gives_status(self):
        org, _ = build(keys=False)
        org.router.routes["gemini-flash"].available = False
        r = say(org, "how is everything going for me?")
        self.assertIn("Since yesterday", r)                     # the records answer this one without any AI
        r = say(org, "why do schools say no to us?")
        self.assertIn("no AI service is answering", r)          # honest, and no page of unrelated status

    def test_research_is_labelled(self):
        org, _ = build()
        r = say(org, "research government schemes for school makerspaces")
        self.assertIn("Atal Tinkering Labs", r)
        self.assertIn("not a live web search", r)

    def test_instruction_filed_to_department(self):
        org, _ = build()
        r = say(org, "send the old visiting cards to the Acme office")
        self.assertIn("Added to the outreach list", r)
        self.assertIn("Nothing is running yet", r)                       # noted is not started, and it says so
        self.assertEqual(org.open_backlog("outreach")[0].text,
                         "send the old visiting cards to the Acme office")

    def test_idea_kept_for_strategist(self):
        org, _ = build()
        r = say(org, "maybe we could do a robotics fair with three schools next year")
        self.assertIn("nothing decided", r)
        self.assertTrue(org.open_backlog("strategy")[0].text.startswith("Idea:"))

    def test_help(self):
        org, _ = build()
        r = say(org, "/start")
        self.assertIn("I never plan or schedule your sessions", r)
        self.assertIn("opportunity: https://", r)

    def test_status_is_per_person(self):
        org, _ = build()
        say(org, "session done, 20 students")
        say(org, "yes")
        self.assertIn("(1 for this person)", org_status(org, "dhruva"))
        self.assertIn("(0 for this person)", org_status(org, "ravi"))


class TestStatusCommand(unittest.TestCase):
    def test_status_without_ai(self):
        org, _ = build(keys=False)
        r = say(org, "status")
        self.assertIn("Sessions confirmed: 0", r)
        self.assertIn("Approvals waiting", r)


class TestSmallTalk(unittest.TestCase):
    def test_greeting_gibberish_and_general_list(self):
        org, _ = build(keys=False)
        self.assertIn(", sir.", say(org, "hi"))                          # the founder is "sir" by default
        self.assertIn("nothing needs you", say(org, "Good morning!").lower())
        self.assertIn("'help'", say(org, "asdfgh"))                       # no AI route: the voiced fallback
        self.assertIn("Nothing is running yet", say(org, "send the old banners to the principal"))

    def test_open_conversation_uses_the_voice(self):
        org, seen = build(answer_fn=None)
        reply = say(org, "asdfgh")
        system = seen[-1]["messages"][0]["content"]
        self.assertIn("Jarvis", system)
        self.assertIn('"sir"', system)
        self.assertIn("STATUS:", seen[-1]["messages"][-1]["content"])
        self.assertTrue(reply)

    def test_yes_brings_up_what_is_waiting(self):
        from app.gate.outbound import OutboundAction
        org, _ = build(keys=False)
        r = org.desk.submit(OutboundAction("post", "instagram", tier=1), "A post", "ai:test").request
        self.assertIn("Shall I bring them up", say(org, "hi"))
        org.outbox.messages.clear()
        self.assertIn("Here they are, sir", say(org, "yes please"))
        self.assertTrue(any(f"approve:{r.id}" in [b.id for b in m.buttons] for m in org.outbox.messages))
        self.assertNotIn("Here they are", say(org, "yes") or "")            # answered once only

    def test_brief_offer_never_steals_a_report_confirmation(self):
        from datetime import datetime, timezone

        from app.gate.outbound import OutboundAction
        org, _ = build(keys=False)
        org.desk.submit(OutboundAction("post", "instagram", tier=1), "Old post", "ai:test")
        org.morning_brief(datetime(2026, 12, 3, 2, 47, tzinfo=timezone.utc))
        say(org, "session done, 20 kids")
        reply = say(org, "yes")
        self.assertNotIn("Here they are", reply)
        self.assertTrue(any(f.kind == "participant_count" and f.status.value == "verified" for f in org.facts.all()))

    def test_address_setting(self):
        from app.pa.persona import address, parse_addresses
        self.assertEqual(address("meera", parse_addresses("meera=ma'am")), "ma'am")
        self.assertEqual(address("asha_k", {}), "Asha")

    def test_status_uses_india_date(self):
        from datetime import datetime, timedelta, timezone
        org, _ = build(keys=False)
        today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        self.assertIn(f"Today: {today_ist:%a %d %b %Y}", say(org, "status"))


if __name__ == "__main__":
    unittest.main()
