"""LinkedIn and X: platform-specific drafts, Buffer publishing (mocked GraphQL), manual fallback."""
import json
import os
import tempfile
import unittest
from unittest import mock

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.buffer import BufferError, BufferPublisher
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


def fake_buffer(seen, fail=False):
    def handler(request):
        q = json.loads(request.content)["query"]
        seen.append(q)
        if "organizations" in q:
            return httpx.Response(200, json={"data": {"account": {"organizations": [{"id": "org1", "name": "A"}]}}})
        if "channels" in q:
            return httpx.Response(200, json={"data": {"channels": [
                {"id": "ch-li", "name": "Anantam", "service": "linkedin"},
                {"id": "ch-x", "name": "Anantam", "service": "twitter"}]}})
        if fail:
            return httpx.Response(200, json={"data": {"createPost": {"message": "Channel disconnected"}}})
        return httpx.Response(200, json={"data": {"createPost": {"post": {"id": "post-9"}}}})
    return httpx.Client(transport=httpx.MockTransport(handler))


class TestBufferClient(unittest.TestCase):
    def test_publish_text_and_images(self):
        seen = []
        b = BufferPublisher("key", client=fake_buffer(seen))
        self.assertEqual(b.publish("linkedin", 'He said "hi"\nnew line', ["https://os.example/m/1?e=1&s=2"]), "post-9")
        mutation = seen[-1]
        self.assertIn('channelId: "ch-li"', mutation)
        self.assertIn('text: "He said \\"hi\\"\\nnew line"', mutation)      # escaped, can't break the query
        self.assertIn('assets: [{ image: { url: "https://os.example/m/1?e=1&s=2" } }]', mutation)
        self.assertEqual(b.publish("x", "short"), "post-9")
        self.assertIn('channelId: "ch-x"', seen[-1])

    def test_errors(self):
        b = BufferPublisher("key", client=fake_buffer([], fail=True))
        with self.assertRaises(BufferError):
            b.publish("linkedin", "x")
        with self.assertRaises(BufferError):
            BufferPublisher(None).publish("linkedin", "x")


class TestCrossPosting(unittest.TestCase):
    def setup(self, extra):
        files = {f"f{i}": jpeg(60 + i) for i in range(2)}
        tg = PhotoSender(files)
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   SOCIAL_EXTRA_CHANNELS="linkedin,x,tiktok", **extra)
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        with mock.patch("app.media.store.detect_faces", return_value=[]):
            org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 26 students",
                                                 media_ids=list(files), media_kinds=["image", "image"]))
            org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
        return org, tg

    def test_drafts_per_platform(self):
        org, tg = self.setup({})
        self.assertEqual(org.social.extra_channels, ["linkedin", "x"])
        by_channel = {r.action.channel: r for r in org.desk.pending()}
        self.assertEqual(set(by_channel), {"instagram", "linkedin", "x"})
        self.assertIn(f"{org.settings.org_name} is {org.settings.about}.", by_channel["linkedin"].draft)
        self.assertLessEqual(len(by_channel["x"].draft), 270)
        self.assertIn("26 students", by_channel["x"].draft)

    def test_linkedin_via_buffer_and_manual_without(self):
        seen = []
        org, tg = self.setup({"BUFFER_API_KEY": "k", "DASHBOARD_SECRET": "s",
                              "PUBLIC_BASE_URL": "https://os.example.test"})
        org.publisher.buffer = BufferPublisher("k", client=fake_buffer(seen))
        li = [r for r in org.desk.pending() if r.action.channel == "linkedin"][0]
        org.desk.handle_button("dhruva", f"facesok:{li.id}")
        self.assertEqual(org.publisher.published[li.id], "post-9")
        self.assertIn("/m/", seen[-1])

        org2, _ = self.setup({})
        x = [r for r in org2.desk.pending() if r.action.channel == "x"][0]
        org2.desk.handle_button("dhruva", f"facesok:{x.id}")
        self.assertEqual(org2.publisher.published[x.id], "manual")
        self.assertTrue(any(h.title == "Post this on X" for h in org2.handoffs.active()))

    def test_buffer_post_is_recorded_as_queued_with_long_lived_links(self):
        import re
        import time
        from urllib.parse import parse_qs, urlparse

        from app.departments.publisher import BUFFER_LINK_TTL_SECONDS, check_media_sig
        seen, events = [], []
        org, tg = self.setup({"BUFFER_API_KEY": "k", "DASHBOARD_SECRET": "s",
                              "PUBLIC_BASE_URL": "https://os.example.test"})
        org.events.subscribe("post.published", lambda e: events.append(e.type))
        org.events.subscribe("post.queued", lambda e: events.append(e.type))
        org.publisher.buffer = BufferPublisher("k", client=fake_buffer(seen))
        li = [r for r in org.desk.pending() if r.action.channel == "linkedin"][0]
        org.desk.handle_button("dhruva", f"facesok:{li.id}")             # photos: the face check (ADR-0026)
        self.assertIn("mode: addToQueue", seen[-1])
        self.assertEqual(org.publisher.queued[li.id], "linkedin")          # in Buffer's queue, not "published"
        self.assertEqual(events, ["post.queued"])
        url = urlparse(re.search(r'url: "([^"]+)"', seen[-1]).group(1))
        q = parse_qs(url.query)
        exp = int(q["e"][0])
        self.assertGreater(exp, time.time() + BUFFER_LINK_TTL_SECONDS - 60)  # good for Buffer's queue, not 2 hours
        self.assertTrue(check_media_sig("s", url.path.rsplit("/", 1)[1], exp, q["s"][0]))
        org.desk.handle_button("dhruva", f"facesok:{li.id}")                # never sent twice
        self.assertEqual(sum("createPost" in q for q in seen), 1)


if __name__ == "__main__":
    unittest.main()
