"""What a restart, a missed day or a missing chat used to lose (ADR-0019), and what Arthur remembers when asked to."""
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone

import httpx

from app.channels.model import InboundMessage
from app.channels.senders import SendError
from app.config import Settings
from app.core.facts import Sensitivity
from app.gate.outbound import OutboundAction
from app.pa.reminders import parse_new_date
from app.router import probe
from app.router.adapters import build_router
from app.router.policy import CallResult, Priority
from app.wiring import build_org
from app.workflows.scheduler import Job, Scheduler
from tests.test_e2e_loop import ENV, FakeSender


class Broken:
    def send(self, to, text, buttons=None):
        raise SendError("telegram: down")


class Base(unittest.TestCase):
    extra: dict[str, str] = {}

    def setUp(self):
        self.env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "aos.db"), **self.extra)
        self.org = self.build(FakeSender())

    def build(self, sender):
        client = httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})))
        return build_org(Settings(), env=self.env, senders={"telegram": sender},
                         router=build_router(Settings(), env=self.env, client=client, claude_lane_active=False))

    def say(self, text, chat="100", channel="telegram"):
        r = self.org.dispatcher.handle(InboundMessage(channel, chat, text=text)) or ""
        self.org.deliver()
        return r


class TestRestart(Base):
    def test_daily_send_caps_are_not_reset(self):
        today = date.today()
        for _ in range(3):
            self.org.gate.record_sent(OutboundAction("email", "email", tier=2), today)
        self.org.deliver()
        self.assertEqual(self.build(FakeSender()).gate.sent_counts(), [["email", today.isoformat(), 3]])

    def test_free_ai_use_is_not_forgotten(self):
        res = self.org.router.call("classify", Sensitivity.INTERNAL, {"messages": []}, priority=Priority.INTERACTIVE)
        self.assertIsInstance(res, CallResult)
        self.org.deliver()
        self.assertEqual(self.build(FakeSender()).router.quotas.dump(), self.org.router.quotas.dump())
        self.assertEqual(self.org.router.quotas.dump()[0][2], 1)

    def test_an_undelivered_message_is_sent_once_after_the_restart(self):
        self.org = self.build(Broken())
        self.org.message("asha", "please check the captions")
        self.org.deliver()
        tg = FakeSender()
        self.org = self.build(tg)
        self.org.deliver()
        self.assertEqual([t for _, t, _ in tg.sent], ["please check the captions"])
        again = FakeSender()
        self.build(again).deliver()
        self.assertEqual(again.sent, [])


class TestNoChatLinked(Base):
    extra = {"TEAM_IDS": "dashboard:dhruva=dhruva,telegram:200=asha"}

    def test_a_message_waits_on_the_screen_instead_of_vanishing(self):
        self.org.message("dhruva", "The weekly report is ready.")
        self.org.deliver()
        self.org = self.build(FakeSender())
        self.assertEqual([n.text for n in self.org.notices.of("dhruva", unread=True)], ["The weekly report is ready."])
        self.assertIn("weekly report", self.say("notices", chat="dhruva", channel="dashboard"))
        self.assertEqual(self.say("notices", chat="dhruva", channel="dashboard"), "No new messages.")
        self.assertEqual(self.org.notices.of("asha"), [])


class TestMemory(Base):
    def test_a_preference_reaches_every_department_and_survives(self):
        self.say("remember: never use exclamation marks in posts")
        self.org = self.build(FakeSender())
        self.say("critique our pitch")
        self.assertIn("never use exclamation marks", self.org.lane.queued()[0].context)
        self.assertIn("1. never use exclamation marks", self.say("what do you remember"))

    def test_a_contradiction_is_asked_about_not_piled_up(self):
        self.say("remember: posts go out at 6 pm")
        r = self.say("remember: posts go out at 8 pm")
        self.assertIn("I already remember", r)
        self.say("replace")
        text = self.say("what do you remember")
        self.assertIn("8 pm", text)
        self.assertNotIn("6 pm", text)

    def test_forget_takes_it_back(self):
        self.say("remember: always tag the school")
        self.assertIn("Forgotten", self.say("forget 1"))
        self.assertIn("Nothing yet", self.say("what do you remember"))

    def test_only_the_founder_sets_it(self):
        self.assertIn("Only the founder", self.say("remember: pay me", chat="300"))

    def test_decisions_come_back_with_their_date(self):
        self.say("decided: the February showcase is at the library")
        self.say("yes")
        self.assertIn("library", self.say("what did we decide last week?"))


class TestScheduler(unittest.TestCase):
    MON = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)

    def run_from(self, last, days_late, hour=time(9, 0)):
        ran = []
        s = Scheduler(last_run={"weekly": last} if last else {})
        s.add(Job("weekly", hour, ran.append, weekday=0))
        for _ in range(2):
            s.tick(self.MON + timedelta(days=days_late))
        return len(ran)

    def test_a_missed_weekly_job_runs_once_when_the_computer_is_back(self):
        self.assertEqual(self.run_from("2026-12-14", 2), 1)          # off on Monday, back on Wednesday
        self.assertEqual(self.run_from("2026-12-21", 2), 0)          # it did run on Monday
        self.assertEqual(self.run_from("2026-12-14", 5), 0)          # too late: next Monday then
        self.assertEqual(self.run_from(None, 2), 0)                  # a new installation has missed nothing

    def test_a_late_run_does_not_cancel_the_next_one(self):
        self.assertEqual(self.run_from("2026-12-23", 7), 1)


class TestDates(unittest.TestCase):
    def test_new_year_and_impossible_dates(self):
        d = date(2026, 12, 24)
        self.assertEqual(parse_new_date("workshop on 5/1", d), date(2027, 1, 5))
        self.assertEqual(parse_new_date("it was on 20/12", d), date(2026, 12, 20))
        self.assertIsNone(parse_new_date("on 31/2", d))
        self.assertIsNone(parse_new_date("open 24/7", d))


class TestProbe(Base):
    extra = {"KOKORO_URL": "http://127.0.0.1:8880", "WHISPER_URL": "http://127.0.0.1:8001"}

    def setUp(self):
        super().setUp()
        probe._seen.clear()

    def test_an_address_is_not_a_running_service(self):
        def refused(url, timeout):
            raise httpx.ConnectError("refused")
        got = {v["route"]: v["state"] for v in probe.voices(self.org.router, get=refused)}
        self.assertEqual(got, {"kokoro-local": "not_running", "chatterbox-local": "not_set_up"})
        self.assertFalse(any(e["on"] and e["local"] for e in probe.ears(self.org.router, get=refused)))
        probe._seen.clear()
        up = {v["route"]: v["on"] for v in probe.voices(self.org.router, get=lambda url, timeout: httpx.Response(200))}
        self.assertTrue(up["kokoro-local"])

    def test_a_resting_cloud_ear_is_not_ready(self):
        r = self.org.router
        self.assertEqual(next(e["state"] for e in probe.ears(r) if e["route"] == "groq-whisper"), "ready")
        r.health.rest("groq-whisper", r.clock(), 600)
        self.assertEqual(next(e["state"] for e in probe.ears(r) if e["route"] == "groq-whisper"), "resting")

    def test_nothing_offers_to_listen_that_cannot(self):
        self.assertEqual({r.name for r in self.org.router.routes.values() if "transcribe" in r.capabilities},
                         {"groq-whisper", "cf-whisper", "whisper-local"})


class TestCloudflareEars(unittest.TestCase):
    def test_the_documented_request(self):
        import base64
        import json
        seen = {}

        def handler(request):
            seen["url"], seen["body"] = str(request.url), json.loads(request.content)
            return httpx.Response(200, json={"result": {"text": " what's waiting? "}, "success": True})
        env = {"CLOUDFLARE_API_TOKEN": "t", "CLOUDFLARE_ACCOUNT_ID": "acc"}
        from app.router.adapters import PROVIDERS
        env[PROVIDERS["cloudflare"].key_env] = "t"
        router = build_router(Settings(), env=env, claude_lane_active=False,
                              client=httpx.Client(transport=httpx.MockTransport(handler)))
        res = router.call("transcribe", Sensitivity.PUBLIC, {"audio": b"abc", "filename": "a.webm"})
        self.assertEqual(res.output, "what's waiting?")
        self.assertTrue(seen["url"].endswith("/accounts/acc/ai/run/@cf/openai/whisper-large-v3-turbo"))
        self.assertEqual(base64.b64decode(seen["body"]["audio"]), b"abc")


if __name__ == "__main__":
    unittest.main()
