"""A realistic day, end to end, through the real webhook, with a restart in the middle.

Morning brief -> founder notes an upcoming session -> reminder -> report with photos and a voice note ->
confirmation -> Claude-written posts, cover and reel -> approvals by the social lead -> guided posting job ->
a lead replies -> hand-off with a drafted reply -> won -> celebration post -> weekly report. Nothing is lost
across the restart, and nothing goes out without approval.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.departments.outreach import Stage
from app.router.adapters import build_router
from app.wiring import build_org
from tests.test_growth import CAMPAIGN, FakeIMAP, FakeSMTP, mail
from tests.test_media import jpeg
from tests.test_reels import VideoSender

TG = "tg-secret"
IST = timezone(timedelta(hours=5, minutes=30))


def ai(request):
    body = json.loads(request.content) if request.headers.get("content-type", "").startswith("application/json") \
        else None
    if body is None:                                         # a voice note
        return httpx.Response(200, json={"text": "session ho gaya, 26 bachche aaye the, wind tunnel test kiya"})
    system = body["messages"][0]["content"]
    if "Reply with one word: inquiry" in system:
        out = "other"
    elif "Draft a short, warm reply" in system:
        out = "Hi Priya, thank you! [Add a time for the call]. Team Anantam"
    elif "Rewrite the note" in system:
        out = "We saw that Acme Foundation funds STEM labs in Delhi government schools."
    else:
        out = "ok"
    return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})


class TestDayInTheLife(unittest.TestCase):
    def build(self):
        router = build_router(Settings(), env=self.env, client=httpx.Client(transport=httpx.MockTransport(ai)),
                              claude_lane_active=False)
        org = build_org(Settings(), env=self.env, router=router, senders={"telegram": self.tg})
        org.outreach.smtp.smtp_factory = FakeSMTP
        org.outreach.imap.imap_factory = FakeIMAP
        state = AppState(Secrets(TG, None, None), org.dispatcher, outbox=org.outbox, org=org)
        return org, TestClient(create_app(state), base_url="https://testserver")

    def setUp(self):
        FakeSMTP.sent, FakeIMAP.inbox = [], []
        self.files = {f"p{i}": jpeg(200 + i) for i in range(5)}
        self.files["v1"] = b"OggS-voice"
        self.tg = VideoSender(self.files)
        self.env = dict(ENV_DAY, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "aos.db"))
        self.org, self.c = self.build()
        self.mid = 0

    def tg_send(self, chat, text=None, photos=(), voice=None, button=None):
        self.mid += 1
        if button:
            upd = {"callback_query": {"id": str(self.mid), "from": {"id": chat}, "data": button}}
        else:
            m = {"message_id": self.mid, "from": {"id": chat}}
            if voice:
                m["voice"] = {"file_id": voice}
            elif photos:
                m["photo"] = [{"file_id": photos[0]}]
                m["caption"] = text or ""
            else:
                m["text"] = text
            upd = {"message": m}
        r = self.c.post("/webhooks/telegram", json=upd, headers={"X-Telegram-Bot-Api-Secret-Token": TG})
        self.assertEqual(r.status_code, 200)

    def last_to(self, chat):
        return [t for to, t, _ in self.tg.sent if to == str(chat)][-1]

    def cards_to(self, chat, contains):
        return [(t, b) for to, t, b in self.tg.sent if to == str(chat) and b and contains in t]

    def test_a_day(self):
        org = self.org
        # 07:00 IST the PA is quiet; at 08:17 the morning brief arrives.
        org.scheduler.tick(datetime(2026, 12, 3, 2, 50, tzinfo=timezone.utc))
        self.assertTrue(any("Brief for Thu 03 Dec" in t for _, t, _ in self.tg.sent))

        # The founder notes an upcoming session; the PA reads it back.
        today = datetime.now(timezone(timedelta(hours=5, minutes=30)))        # messages carry the real clock
        self.tg_send(100, f"We have a workshop at the Sector 15 NGO school on {today.day}/{today.month}")
        self.tg_send(100, "yes")
        self.assertIn("Noted for", self.last_to(100))

        # A voice-note report plus photos (several Telegram messages, as phones send them).
        with mock.patch("app.media.store.detect_faces", return_value=[(30, 30, 40, 40)]):
            self.tg_send(100, voice="v1")
            self.assertIn('Heard: "session ho gaya, 26 bachche', self.last_to(100))
            self.assertIn("Confirm 26 students", self.last_to(100))
            for pid in ("p0", "p1", "p2", "p3", "p4"):
                self.tg_send(100, "", photos=[pid])
            org.fetch_media()
            self.tg_send(100, "yes")

        # Restart in the middle of the day: everything waits where it was.
        org.save_state()
        org2, self.c = self.build()
        org = self.org = org2
        self.assertEqual(len(org.social.waiting), 1)                    # Claude caption job survived
        job = org.lane.claim_next()
        self.assertEqual(job.kind, "social.caption")
        org.lane.complete(job.id, "INSTAGRAM:\n26 students tested their racers in a wind tunnel today."
                                  "\n#STEMForAll #Anantam\n\nCOVER:\nWind tunnel day")
        org.deliver()
        dump = [r for r in org.desk.pending() if r.draft.startswith("Photo dump")][0]
        self.assertEqual(org.media.assets[dump.media[0]].source, "cover")
        self.assertEqual(org.render_reels(size=(108, 192)), 1)
        reel = [r for r in org.desk.pending() if r.draft.startswith("Reel draft")][0]

        # The social lead approves both; nothing posts automatically (no Instagram keys), so guided jobs.
        self.tg_send(200, button=f"facesok:{dump.id}")      # looked at the photos (ADR-0026)
        self.tg_send(200, button=f"facesok:{reel.id}")
        jobs = {h.title for h in org.handoffs.active()}
        self.assertIn("Post this on Instagram", jobs)
        self.assertIn("Post this reel with a trending sound", jobs)
        self.assertTrue(self.tg.videos)

        # Outreach: a campaign written by Claude, approved once; a lead replies; a person takes over.
        self.tg_send(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi "
                          "government schools | Priya Sharma")
        self.tg_send(100, "campaign: Arduino kits | csr | 3 CSR calls in December")
        job = org.lane.claim_next()
        org.lane.complete(job.id, CAMPAIGN)
        org.deliver()
        camp = self.cards_to(100, "Campaign: Arduino kits")[0]
        self.tg_send(100, button=[b for b in camp[1] if b.startswith("approve:")][0])
        org.outreach.send_due(datetime.now(timezone.utc))
        self.assertEqual(FakeSMTP.sent[0]["To"], "csr@acme.example.org")
        FakeIMAP.inbox = [mail("Priya <csr@acme.example.org>", "Re: kits", "Yes, let's talk on Friday.")]
        org.outreach.read_inbox(datetime.now(timezone.utc))
        org.deliver()
        reply_job = [h for h in org.handoffs.active() if h.title.startswith("Reply to Priya")][0]
        self.tg_send(100, button=f"hdone:{reply_job.id}")
        self.tg_send(100, "won: Acme | sponsoring 10 Arduino kits")
        self.assertEqual(org.outreach.by_email("csr@acme.example.org").stage, Stage.WON)
        self.assertTrue([r for r in org.desk.pending() if r.drafted_by == "ai:social (celebration)"])

        # Sunday evening: the weekly report counts it all.
        body = org.founder_report(datetime.now(timezone.utc) + timedelta(minutes=5))
        self.assertIn("1 session(s) confirmed, 26 students", body)
        self.assertIn("won 1", body)

        # Throughout: nothing went public without an approval, and no stranger got anything.
        self.assertFalse(any(to not in ("100", "200", "300") for to, _, _ in self.tg.sent))


ENV_DAY = {"EMAIL_REVIEW": "campaign", "TEAM_IDS": "telegram:100=dhruva,telegram:200=asha,telegram:300=ravi",
           "TEAM_ROLES": "dhruva=founder,asha=social_media_lead,ravi=volunteer", "GROQ_API_KEY": "test",
           "SOCIAL_WRITER": "claude", "OUTREACH_EMAIL": "o@anantam.example", "OUTREACH_APP_PASSWORD": "app-pass",
           "AOS_SCHEDULER": "0"}


if __name__ == "__main__":
    unittest.main()
