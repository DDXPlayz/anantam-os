"""'Make a post about X': social writes the whole post and a cover, and it waits for approval. Nothing posts."""
import json
import os
import tempfile
import unittest

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.router.adapters import build_router
from app.wiring import build_org
from tests.test_growth import ENV, FakeSender

GOOD = ("POST:\nOur robotics club built line-following robots this week. Students tested, failed, fixed and "
        "tried again until their robots finished the track.\n#STEMForAll #Robotics #Anantam\n"
        "COVER:\nRobots on the track\nSUBTITLE:\nRobotics club, Anantam")


def ai_returning(text):
    def handler(request):
        body = json.loads(request.content)
        system = body["messages"][0]["content"] if body.get("messages") else ""
        out = text if "Write one" in system else "ok"
        return httpx.Response(200, json={"choices": [{"message": {"content": out}}]})
    return handler


class Base(unittest.TestCase):
    writer = "free"
    ai = staticmethod(ai_returning(GOOD))

    def setUp(self):
        self.env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "aos.db"), SOCIAL_WRITER=self.writer)
        self.tg = FakeSender()
        self.org = self.build()

    def build(self):
        router = build_router(Settings(), env=self.env, client=httpx.Client(transport=httpx.MockTransport(self.ai)),
                              claude_lane_active=self.writer == "claude")
        return build_org(Settings(), env=self.env, router=router, senders={"telegram": self.tg})

    def say(self, chat, text=None, button=None):
        r = self.org.dispatcher.handle(InboundMessage("telegram", str(chat), text=text or "", button_reply=button))
        self.org.deliver()
        return r

    def post_cards(self, chat="100"):
        return [r for r in self.org.desk.pending() if r.action.kind == "post"]


class TestNoModelAnswers(Base):
    ai = staticmethod(lambda request: httpx.Response(503))

    def test_the_plain_post_ends_with_real_hashtags(self):
        self.org = build_org(Settings(hashtags="#MakeThings #Anantam"), env=self.env, senders={"telegram": self.tg},
                             router=build_router(Settings(), env=self.env,
                                                 client=httpx.Client(transport=httpx.MockTransport(self.ai))))
        self.say(100, "Arthur, make an Instagram post about our robotics club building line-following robots")
        draft = self.post_cards()[0].draft
        self.assertIn("#MakeThings", draft)
        self.assertNotIn("{", draft)


class TestFreeModelWrites(Base):
    def test_post_request_ends_on_the_approval_desk_with_a_cover(self):
        r = self.say(100, "Arthur, make an Instagram post about our robotics club building line-following robots")
        self.assertIn("ready for approval", r)
        cards = self.post_cards()
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card.action.channel, "instagram")
        self.assertIn("line-following robots", card.draft)
        self.assertIn("#STEMForAll", card.draft)
        self.assertTrue(card.drafted_by.startswith("ai:social (model:"))
        self.assertEqual(len(card.media), 1)
        self.assertTrue(os.path.exists(self.org.media.assets[card.media[0]].postable_path))
        self.assertTrue(any("Approve" in str(b) or b for _, _, b in self.tg.sent))

    def test_approving_never_posts_without_accounts(self):
        self.say(100, "make a post about our robotics club building line-following robots")
        card = self.post_cards()[0]
        self.say(100, button=f"approve:{card.id}")
        jobs = [h.title for h in self.org.handoffs.active()]
        self.assertTrue(any("Post this on Instagram" in t for t in jobs), jobs)

    def test_linkedin_when_asked(self):
        self.say(100, "write a linkedin post about our robotics club building line-following robots")
        self.assertEqual(self.post_cards()[0].action.channel, "linkedin")

    def test_volunteers_cannot_order_posts(self):
        self.assertNotIn("ready for approval", self.say(300, "make a post about our robotics club robots") or "")


class TestInventedNumbersAreRejected(Base):
    ai = staticmethod(ai_returning(GOOD.replace("this week", "this week with 120 students")))

    def test_template_when_the_model_invents_a_number(self):
        self.say(100, "make a post about our robotics club building line-following robots")
        card = self.post_cards()[0]
        self.assertEqual(card.drafted_by, "ai:social (template)")
        self.assertNotIn("120", card.draft)

    def test_numbers_the_founder_gave_are_allowed(self):
        self.org.router = build_router(Settings(), env=self.env,
                                       client=httpx.Client(transport=httpx.MockTransport(ai_returning(
                                           GOOD.replace("this week", "this week with 40 students")))),
                                       claude_lane_active=False)
        self.say(100, "make a post about 40 students in our robotics club building robots")
        self.assertIn("40 students", self.post_cards()[0].draft)


class TestClaudeWrites(Base):
    writer = "claude"

    def test_claude_lane_writes_then_card(self):
        r = self.say(100, "make a post about our robotics club building line-following robots")
        self.assertIn("queued for Claude", r)
        self.assertEqual(self.post_cards(), [])
        job = self.org.lane.claim_next()
        self.assertEqual(job.kind, "social.post")
        self.org.lane.complete(job.id, GOOD)
        card = self.post_cards()[0]
        self.assertEqual(card.drafted_by, "ai:social (claude)")
        self.assertTrue(any("ready for approval" in t for _, t, _ in self.tg.sent))

    def test_request_survives_restart(self):
        self.say(100, "make a post about our robotics club building line-following robots")
        self.org.save_state()
        self.org = self.build()
        job = next(j for j in self.org.lane.queued() if j.kind == "social.post")
        self.org.lane.claim_next()
        self.org.lane.complete(job.id, GOOD)
        self.assertEqual(len(self.post_cards()), 1)


if __name__ == "__main__":
    unittest.main()
