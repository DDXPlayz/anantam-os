"""The week 1 loop, end to end through the real webhook, with a fake AI provider and fake chat senders."""
import tempfile
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.core.facts import Sensitivity, Status
from app.departments.social import grounded, numbers_in
from app.router.adapters import build_router
from app.wiring import build_org

TG = "tg-secret"
ENV = {"TEAM_IDS": "telegram:100=dhruva,telegram:200=asha,telegram:300=ravi",
       "TEAM_ROLES": "dhruva=founder,asha=social_media_lead,ravi=volunteer",
       "GROQ_API_KEY": "test"}


class FakeSender:
    def __init__(self):
        self.sent = []

    def send(self, to, text, buttons=None):
        self.sent.append((to, text, [b.id for b in (buttons or [])]))


def model_replying(text):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
    return httpx.Client(transport=httpx.MockTransport(handler))


def make(caption, tg=None, env=None):
    s = Settings()
    env = dict(ENV, **(env or {}))
    router = build_router(s, env=env, client=model_replying(caption), claude_lane_active=False)
    tg = tg or FakeSender()
    org = build_org(s, env=env, router=router, senders={"telegram": tg})
    state = AppState(Secrets(TG, None, None), org.dispatcher, outbox=org.outbox, router=org.router, org=org)
    return org, tg, TestClient(create_app(state))


_MID = [0]


def tg_msg(client, sender, text=None, photo=False, callback=None):
    _MID[0] += 1
    mid = _MID
    if callback:
        upd = {"callback_query": {"id": str(mid[0]), "from": {"id": sender}, "data": callback}}
    else:
        m = {"message_id": mid[0], "from": {"id": sender}}
        if photo:
            m["photo"] = [{"file_id": f"p{mid[0]}"}]
            m["caption"] = text
        else:
            m["text"] = text
        upd = {"message": m}
    r = client.post("/webhooks/telegram", json=upd, headers={"X-Telegram-Bot-Api-Secret-Token": TG})
    assert r.status_code == 200


class TestLoop(unittest.TestCase):
    def test_report_confirm_draft_approve(self):
        caption = ("28 students built and raced their first balsa cars today. "
                   "Design, test, improve, repeat.\n#STEMForAll #Anantam")
        from tests.test_media import PhotoSender, jpeg      # here, not at the top: test_media imports this module

        class AnyPhoto(dict):
            def __missing__(self, file_id):
                return jpeg(28)

        # The photo is really fetched, so the draft carries it and its face check (ADR-0026).
        org, tg, c = make(caption, tg=PhotoSender(AnyPhoto()), env={"AOS_MEDIA_DIR": tempfile.mkdtemp()})

        with mock.patch("app.media.store.detect_faces", return_value=[]):
            tg_msg(c, 100, "session ho gaya, about 30 kids, they loved the wind tunnel", photo=True)
            self.assertIn("Confirm 30 students", tg.sent[-1][1])
            tg_msg(c, 100, "28")                              # founder corrects the number
        to_founder = [t for to, t, b in tg.sent if to == "100"]
        confirmed = next(i for i, t in enumerate(to_founder) if "Confirmed with 28 students" in t)
        card = next(i for i, t in enumerate(to_founder) if t.startswith("Post for instagram"))
        self.assertLess(confirmed, card)                       # the reply comes first, then the draft

        count = [f for f in org.facts.all() if f.kind == "participant_count" and org.facts.is_current(f.id)][0]
        self.assertEqual((count.value, count.status), (28, Status.VERIFIED))

        # Approval card went to the founder and the social media lead, not the volunteer.
        cards = [(to, t, b) for to, t, b in tg.sent if b]
        self.assertEqual(sorted(to for to, _, _ in cards), ["100", "200"])
        self.assertIn("28 students", cards[0][1])
        self.assertTrue(org.desk.pending()[0].media)
        self.assertNotIn("approve:" + org.desk.pending()[0].id, cards[0][2])  # no plain Approve before the look
        approve = [b for b in cards[0][2] if b.startswith("facesok:")][0]      # a photo: the face check (ADR-0026)

        tg_msg(c, 300, callback=approve)                      # volunteer can't
        self.assertIn("can't approve", tg.sent[-1][1])
        before = len(tg.sent)
        tg_msg(c, 200, callback=approve)                      # social lead can
        self.assertIn("Approved", tg.sent[before][1])         # the reply first, then the posting job
        self.assertEqual(org.desk.pending(), [])
        self.assertEqual(org.social.log[-1]["source"], "model:groq-large")

    def test_invented_number_falls_back_to_template(self):
        org, tg, c = make("45 students joined us today! #STEM")       # model invents 45
        tg_msg(c, 100, "workshop done, 30 students")
        tg_msg(c, 100, "yes")
        card = [t for to, t, b in tg.sent if b][0]
        self.assertIn("30 students", card)
        self.assertNotIn("45", card)
        self.assertEqual(org.social.log[-1]["source"], "template")
        self.assertEqual(org.social.log[0]["reason"], "ungrounded number")

    def test_no_model_still_works(self):
        s = Settings()
        tg = FakeSender()
        org = build_org(s, env=dict(ENV, GROQ_API_KEY=""), senders={"telegram": tg})
        state = AppState(Secrets(TG, None, None), org.dispatcher, outbox=org.outbox, org=org)
        c = TestClient(create_app(state))
        tg_msg(c, 100, "session done, 22 students")
        tg_msg(c, 100, "haan")
        self.assertTrue(any("22 students" in t for _, t, b in tg.sent if b))

    def test_participant_facts_never_in_prompt(self):
        seen = []

        def handler(request):
            seen.append(request.content.decode())
            return httpx.Response(200, json={"choices": [{"message": {"content": "Great day. #STEM"}}]})
        s = Settings()
        router = build_router(s, env=ENV, client=httpx.Client(transport=httpx.MockTransport(handler)),
                              claude_lane_active=False)
        org = build_org(s, env=ENV, router=router, senders={"telegram": FakeSender()})
        from app.core.facts import Fact
        f = org.facts.add(Fact(subject="activity:x", kind="student_names", value="Riya, Aman", source="s",
                               writer="dhruva", sensitivity=Sensitivity.PARTICIPANT))
        org.facts.verify(f.id, "dhruva", human=True)
        org.social.propose("activity:x")
        self.assertTrue(seen)
        self.assertTrue(all("Riya" not in body for body in seen))

    def test_messages_kept_when_no_sender(self):
        org = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1"), senders={})
        org.outbox.send("telegram", "100", "hello")
        self.assertEqual(org.deliver(), 0)
        self.assertEqual(len(org.outbox.messages), 1)


class TestGrounding(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(numbers_in("28 students, 1,200 km, #STEM2026"), {28, 1200})
        self.assertTrue(grounded("28 students in 2026", {28}))
        self.assertFalse(grounded("30 students", {28}))


if __name__ == "__main__":
    unittest.main()
