"""Approved posts get published: through the Instagram API when connected, otherwise as a guided hand-off."""
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.publisher import InstagramPublisher, caption_of, check_media_sig, sign_media
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


def setup(extra_env=None):
    files = {f"f{i}": jpeg(30 + i) for i in range(2)}
    tg = PhotoSender(files)
    env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
               **(extra_env or {}))
    org = build_org(Settings(), env=env, senders={"telegram": tg})
    with mock.patch("app.media.store.detect_faces", return_value=[]):
        org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 18 students",
                                             media_ids=list(files), media_kinds=["image", "image"]))
        org.deliver()
        org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
        org.deliver()
    return org, tg, org.desk.pending()[0]


class TestManualFallback(unittest.TestCase):
    def test_approved_post_becomes_a_guided_job_for_the_social_lead(self):
        org, tg, req = setup()
        org.desk.handle_button("asha", f"facesok:{req.id}")
        org.deliver()
        h = org.handoffs.active()[0]
        self.assertEqual(h.title, "Post this on Instagram")
        self.assertIn("Save the 2 photos", h.steps[0])
        self.assertEqual(h.copy[0][0], "Caption")
        self.assertNotIn("Photo dump:", h.copy[0][1])          # the card header is not part of the caption
        self.assertEqual(org.publisher.published[req.id], "manual")
        self.assertTrue(any(to == "200" for to, _ in tg.albums))   # the social lead got the photos


class TestInstagram(unittest.TestCase):
    def test_carousel_publish_and_signed_links(self):
        calls, checked = [], []

        def ig(request):
            if request.method == "GET":                # each container is checked before it is used
                checked.append(request.url.path.rsplit("/", 1)[1])
                return httpx.Response(200, json={"status_code": "FINISHED"})
            data = parse_qs(request.content.decode())
            calls.append((request.url.path, data))
            n = len(calls)
            return httpx.Response(200, json={"id": f"id{n}"})
        env = {"IG_USER_ID": "1784", "IG_ACCESS_TOKEN": "ig-token", "DASHBOARD_SECRET": "sig-secret",
               "PUBLIC_BASE_URL": "https://os.example.test"}
        org, tg, req = setup(env)
        org.publisher.instagram = InstagramPublisher("1784", "ig-token",
                                                     client=httpx.Client(transport=httpx.MockTransport(ig)))
        org.desk.handle_button("asha", f"facesok:{req.id}")
        self.assertEqual([c[0] for c in calls], ["/v23.0/1784/media", "/v23.0/1784/media", "/v23.0/1784/media",
                                                 "/v23.0/1784/media_publish"])
        self.assertEqual(calls[2][1]["media_type"], ["CAROUSEL"])
        self.assertEqual(calls[2][1]["children"], ["id1,id2"])
        self.assertEqual(org.publisher.published[req.id], "id4")
        self.assertEqual(checked, ["id1", "id2", "id3"])                  # both pictures and the carousel
        self.assertEqual(org.handoffs.active(), [])

        # The image links Instagram fetched work, but only while signed and only for approved posts.
        url = calls[0][1]["image_url"][0]
        parsed = urlparse(url)
        self.assertEqual(parse_qs(parsed.query)["f"], ["ig"])               # the Instagram-shaped copy
        state = AppState(Secrets("t", None, None), org.dispatcher, outbox=org.outbox, org=org)
        c = TestClient(create_app(state), base_url="https://testserver")
        self.assertEqual(c.get(parsed.path + "?" + parsed.query).status_code, 200)
        self.assertEqual(c.get(parsed.path + "?e=9999999999&s=forged").status_code, 404)
        self.assertEqual(c.get(parsed.path).status_code, 404)

    def test_api_failure_falls_back_to_manual(self):
        env = {"IG_USER_ID": "1784", "IG_ACCESS_TOKEN": "ig-token", "DASHBOARD_SECRET": "s",
               "PUBLIC_BASE_URL": "https://os.example.test"}
        org, tg, req = setup(env)
        org.publisher.instagram = InstagramPublisher(
            "1784", "ig-token", client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400))))
        org.desk.handle_button("dhruva", f"facesok:{req.id}")
        self.assertEqual(org.publisher.published[req.id], "manual")
        self.assertNotIn("ig-token", " ".join(org.publisher.errors))

    def test_unapproved_media_not_served(self):
        env = {"DASHBOARD_SECRET": "s", "PUBLIC_BASE_URL": "https://os.example.test"}
        org, tg, req = setup(env)
        asset = req.media[0]
        exp = int(time.time()) + 60
        state = AppState(Secrets("t", None, None), org.dispatcher, outbox=org.outbox, org=org)
        c = TestClient(create_app(state), base_url="https://testserver")
        self.assertEqual(c.get(f"/m/{asset}?e={exp}&s={sign_media('s', asset, exp)}").status_code, 404)


def ig_recorder(calls):
    def ig(request):
        calls.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"status_code": "FINISHED"})
        return httpx.Response(200, json={"id": f"id{len(calls)}"})
    return httpx.Client(transport=httpx.MockTransport(ig))


class TestGateAtSendTime(unittest.TestCase):
    """The gate runs again at the moment of posting, not only at approval."""

    def approved_for_later(self):
        env = {"IG_USER_ID": "1784", "IG_ACCESS_TOKEN": "ig-token", "DASHBOARD_SECRET": "s",
               "PUBLIC_BASE_URL": "https://os.example.test"}
        org, tg, req = setup(env)
        calls = []
        org.publisher.instagram = InstagramPublisher("1784", "ig-token", client=ig_recorder(calls))
        org.publisher.hold_until = lambda rid: datetime.now(timezone.utc) + timedelta(hours=3)   # a planned slot
        org.desk.handle_button("asha", f"facesok:{req.id}")           # photos: the face check (ADR-0026)
        self.assertEqual(calls, [])
        return org, req, calls

    def test_daily_cap_at_send_time_keeps_it_queued_then_it_goes(self):
        org, req, calls = self.approved_for_later()
        org.gate.caps["post"] = 0                              # the day's posts went out meanwhile
        self.assertEqual(org.publisher.publish(req), "held")
        self.assertEqual(calls, [])
        self.assertNotIn(req.id, org.publisher.published)
        self.assertIn("daily cap", org.publisher.waiting[req.id])
        self.assertIn("stays queued", org.publisher.errors[-1])
        n = len(org.publisher.errors)
        org.publisher.retry_waiting()                          # same reason: said once, not on every retry
        self.assertEqual(len(org.publisher.errors), n)
        self.assertEqual(calls, [])
        org.gate.caps["post"] = 5                              # the next day
        self.assertEqual(org.publisher.retry_waiting(), 1)
        self.assertTrue(calls and calls[-1].endswith("/media_publish"))
        self.assertNotIn(req.id, org.publisher.waiting)
        self.assertNotEqual(org.publisher.published.get(req.id), "manual")

    def test_retracted_fact_blocks_the_post_and_no_hand_off(self):
        org, req, calls = self.approved_for_later()
        fact_id = next(iter(req.action.fact_claims))
        org.facts.retract(fact_id, "dhruva")
        self.assertEqual(org.publisher.publish(req), "held")
        self.assertEqual(calls, [])
        self.assertEqual(org.handoffs.active(), [])            # nor handed to a person to post by hand
        self.assertIn("superseded", org.publisher.waiting[req.id])

    def test_publishing_paused_after_approval_holds_it(self):
        org, req, calls = self.approved_for_later()
        org.gate.kill_switches.add("publishing")
        self.assertEqual(org.publisher.publish(req), "held")
        self.assertEqual(calls, [])
        self.assertIn(req.id, org.publisher.held)

    def test_planned_posts_job_retries_the_waiting(self):
        org, req, calls = self.approved_for_later()
        org.gate.caps["post"] = 0
        org.publisher.publish(req)
        org.gate.caps["post"] = 5
        org.publish_planned(datetime.now(timezone.utc))
        self.assertTrue(calls and calls[-1].endswith("/media_publish"))


class TestInstagramShape(unittest.TestCase):
    def test_instagram_gets_signed_links_to_the_shaped_copy(self):
        env = {"IG_USER_ID": "1784", "IG_ACCESS_TOKEN": "ig-token", "DASHBOARD_SECRET": "s",
               "PUBLIC_BASE_URL": "https://os.example.test"}
        org, tg, req = setup(env)
        seen = []

        def ig(request):
            if request.method == "GET":
                return httpx.Response(200, json={"status_code": "FINISHED"})
            seen.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"id": f"id{len(seen)}"})
        org.publisher.instagram = InstagramPublisher("1784", "ig-token",
                                                     client=httpx.Client(transport=httpx.MockTransport(ig)))
        org.desk.handle_button("asha", f"facesok:{req.id}")           # photos: the face check (ADR-0026)
        url = urlparse(seen[0]["image_url"][0])
        q = parse_qs(url.query)
        asset = url.path.rsplit("/", 1)[1]
        self.assertEqual(q["f"], ["ig"])
        self.assertTrue(check_media_sig("s", asset, int(q["e"][0]), q["s"][0], "ig"))
        self.assertFalse(check_media_sig("s", asset, int(q["e"][0]), q["s"][0]))     # not valid for another file
        from PIL import Image

        from app.departments.post_limits import instagram_ratio_ok
        with Image.open(org.media.instagram_copy(org.media.assets[asset])) as im:
            self.assertTrue(instagram_ratio_ok(*im.size))


class TestHelpers(unittest.TestCase):
    def test_signatures_expire(self):
        past = int(time.time()) - 1
        self.assertFalse(check_media_sig("s", "a", past, sign_media("s", "a", past)))
        self.assertFalse(check_media_sig("", "a", 9999999999, sign_media("", "a", 9999999999)))

    def test_caption_of(self):
        self.assertEqual(caption_of("Photo dump: 3 photos\n\nGreat day #STEM"), "Great day #STEM")
        self.assertEqual(caption_of("Just text"), "Just text")


if __name__ == "__main__":
    unittest.main()
