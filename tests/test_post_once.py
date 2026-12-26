"""A social post goes up once, whatever dies or drops at the wrong moment (ADR-0023)."""
import unittest
from unittest import mock

import httpx

from app.config import Settings
from app.core.journal import Journal
from app.departments.buffer import BufferPublisher
from app.departments.platforms import FacebookPage
from app.departments.publisher import InstagramPublisher
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_publisher import setup

KEYS = {"IG_USER_ID": "1784", "IG_ACCESS_TOKEN": "tok", "DASHBOARD_SECRET": "s",
        "PUBLIC_BASE_URL": "https://os.example.test"}


class PowerCut(BaseException):
    pass


class Platform:
    """Instagram and the Facebook Page: counts what is really up, and can fail at the last step."""
    def __init__(self):
        self.up, self.fail, self.on = [], None, "media_publish"

    def __call__(self, request):
        path = request.url.path
        if request.method == "GET":                    # a container's status: ready to publish
            return httpx.Response(200, json={"status_code": "FINISHED"})
        final = path.endswith(("/media_publish", "/feed"))
        if final and path.endswith(self.on) and isinstance(self.fail, int):
            return httpx.Response(self.fail)
        if final:
            self.up.append(path)
        if final and path.endswith(self.on) and self.fail is not None:
            raise self.fail
        return httpx.Response(200, json={"id": f"id{len(self.up)}"})


class Base(unittest.TestCase):
    def setUp(self):
        self.org, self.tg, self.r = setup(KEYS)
        self.net = Platform()
        self.connect()

    def connect(self, facebook=False):
        client = httpx.Client(transport=httpx.MockTransport(self.net))
        self.org.publisher.instagram = InstagramPublisher("1784", "tok", client=client)
        self.org.publisher.facebook = FacebookPage("9", "tok", client=client) if facebook else None

    def approve(self):
        self.org.desk.handle_button("dhruva", f"approve:{self.r.id}")

    def cut_after_posting(self):
        """It is on Instagram, and the power goes before anything else is saved."""
        with mock.patch.object(self.org.publisher, "_cross", side_effect=PowerCut()), self.assertRaises(PowerCut):
            self.approve()

    def restart(self, facebook=False):
        self.net.fail = None
        path = self.org.journal.path if hasattr(self.org.journal, "path") else \
            self.org.journal.db.execute("PRAGMA database_list").fetchone()[2]
        self.org = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", **KEYS),
                             senders={"telegram": self.tg}, journal=Journal(path))
        self.r = self.org.desk.requests[self.r.id]
        self.connect(facebook)

    def jobs(self):
        return [h.title for h in self.org.handoffs.active()]


class PostOnce(Base):
    def test_power_cut_while_posting_becomes_a_job_to_look(self):
        self.net.fail = PowerCut()
        with self.assertRaises(PowerCut):
            self.approve()
        self.restart()
        self.assertEqual(self.r.status.value, "approved")
        self.assertEqual(self.jobs(), ["Check Instagram first, then post this only if it isn't there"])
        self.org.publisher.publish(self.r)
        self.assertEqual(len(self.net.up), 1)
        self.restart()
        self.assertEqual(len(self.jobs()), 1)

    def test_posted_but_not_saved_is_remembered(self):
        self.cut_after_posting()
        self.restart()
        self.assertEqual((self.r.status.value, self.org.publisher.published[self.r.id]), ("approved", "id1"))
        self.assertEqual((len(self.net.up), self.jobs()), (1, []))

    def test_an_interrupted_post_still_reaches_the_facebook_page_once(self):
        self.cut_after_posting()
        self.restart(facebook=True)
        for _ in range(2):
            self.org.publisher.finish()
        self.assertEqual([p.rsplit("/", 1)[1] for p in self.net.up], ["media_publish", "feed"])

    def test_a_dropped_answer_asks_a_person_to_look_first(self):
        for fault in (httpx.ReadTimeout("slow"), 502):
            self.setUp()
            self.net.fail = fault
            self.approve()
            self.assertTrue(self.jobs()[0].startswith("Check Instagram first"), fault)
            self.org.publisher.published.clear()
            self.net.fail = None
            self.org.publisher.publish(self.r)
            self.assertLessEqual(len(self.net.up), 1)

    def test_a_refusal_or_no_connection_is_plainly_by_hand(self):
        for fault in (400, httpx.ConnectError("offline")):
            self.setUp()
            self.net.fail = fault
            self.approve()
            self.assertEqual(self.jobs(), ["Post this on Instagram"])

    def test_the_facebook_page_alone_can_be_unsure(self):
        self.connect(facebook=True)
        self.net.on, self.net.fail = "feed", httpx.ReadTimeout("slow")
        self.approve()
        self.assertEqual(self.org.publisher.published[self.r.id], "id1")
        self.assertEqual(self.jobs(), ["Check whether this post is on the Facebook Page"])

    def test_undo_does_not_pretend(self):
        self.net.fail = httpx.ReadTimeout("slow")
        self.approve()
        from app.channels.model import InboundMessage
        reply = self.org.dispatcher.handle(InboundMessage("telegram", "100", text="undo"))
        self.assertIn("may already be up", self.org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
                      if reply.endswith("no.") else reply)
        self.assertEqual(self.r.status.value, "approved")

    def test_buffer_tells_a_refusal_from_a_dropped_answer(self):
        def server(fault):
            def handle(request):
                q = request.content.decode()
                if "createPost" in q:
                    return httpx.Response(fault)
                if "organizations" in q:
                    return httpx.Response(200, json={"data": {"account": {"organizations": [{"id": "o"}]}}})
                return httpx.Response(200, json={"data": {"channels": [{"id": "c", "service": "linkedin"}]}})
            return BufferPublisher("k", client=httpx.Client(transport=httpx.MockTransport(handle)))
        for fault, unsure in ((500, True), (401, False)):
            with self.assertRaises(Exception) as e:
                server(fault).publish("linkedin", "Hello")
            self.assertEqual(e.exception.unsure, unsure)


if __name__ == "__main__":
    unittest.main()
