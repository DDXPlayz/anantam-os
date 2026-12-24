"""Analyst (Instagram stats by arithmetic) and page-look manager (grid cohesion and cover choice)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import cv2
import httpx
import numpy as np

from app.config import Settings
from app.departments.analyst import GridProfile, InstagramReader, PostStats, look_of, weekly_report
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

NOW = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)


def solid(bgr, size=64):
    return np.full((size, size, 3), bgr, dtype=np.uint8)


def post(i, days_ago, kind="IMAGE", reach=100, likes=10, hour=12):
    ts = (NOW - timedelta(days=days_ago)).replace(hour=hour)
    return PostStats(f"p{i}", kind, ts, likes=likes, comments=1, reach=reach, saves=2, shares=1, caption=f"post {i}")


class TestReport(unittest.TestCase):
    def test_week_on_week_and_formats(self):
        posts = [post(1, 1, "CAROUSEL_ALBUM", 400, 40), post(2, 3, "IMAGE", 100, 5), post(3, 5, "CAROUSEL_ALBUM", 300),
                 post(4, 9, "IMAGE", 100), post(5, 10, "IMAGE", 100), post(6, 12, "IMAGE", 100)]
        r = weekly_report(posts, NOW)
        self.assertIn("3 post(s), total reach 800", r)
        self.assertIn("Reach up 167% on the week before", r)
        self.assertIn('Best post: "post 1"', r)
        self.assertIn("Carousels reach 3.5x more people than Single photos", r)
        self.assertIn("Best day so far", r)

    def test_no_posts_this_week(self):
        self.assertIn("No posts this week", weekly_report([post(1, 10)], NOW))
        self.assertIn("no posts to analyse", weekly_report([], NOW))


class TestReader(unittest.TestCase):
    def test_reads_media_and_insights(self):
        def api(request):
            if request.url.path.endswith("/media"):
                return httpx.Response(200, json={"data": [
                    {"id": "m1", "media_type": "IMAGE", "timestamp": "2026-12-06T10:00:00+0000", "like_count": 12,
                     "comments_count": 3, "caption": "hello", "media_url": "https://cdn.example/m1.jpg"}]})
            if request.url.path.endswith("/insights"):
                return httpx.Response(200, json={"data": [{"name": "reach", "values": [{"value": 250}]},
                                                          {"name": "saved", "values": [{"value": 4}]}]})
            return httpx.Response(404)
        r = InstagramReader("1784", "tok", client=httpx.Client(transport=httpx.MockTransport(api)))
        p = r.recent()[0]
        self.assertEqual((p.likes, p.reach, p.saves, p.interactions), (12, 250, 4, 19))
        self.assertAlmostEqual(p.engagement, 19 / 250)

    def test_asks_the_address_the_token_belongs_to(self):
        for login, host in (("facebook", "graph.facebook.com"), ("instagram", "graph.instagram.com")):
            asked = []

            def api(request, asked=asked):
                asked.append(request.url.host)
                return httpx.Response(200, json={"data": []})
            InstagramReader("1", "t", login=login, client=httpx.Client(transport=httpx.MockTransport(api))).recent()
            self.assertEqual(asked, [host])

    def test_not_configured(self):
        self.assertEqual(InstagramReader(None, None).recent(), [])


class TestLook(unittest.TestCase):
    def test_look_values(self):
        bright_warm = look_of(solid((60, 160, 240)))           # BGR: orange
        dark_cool = look_of(solid((90, 40, 20)))
        self.assertGreater(bright_warm.brightness, dark_cool.brightness)
        self.assertGreater(bright_warm.warmth, 0)
        self.assertLess(dark_cool.warmth, 0)

    def test_cohesion_and_fit(self):
        warm = [look_of(solid((60, 160, 240))) for _ in range(6)]
        mixed = warm[:3] + [look_of(solid((90, 40, 20))) for _ in range(3)]
        self.assertGreater(GridProfile(warm).cohesion(), GridProfile(mixed).cohesion())
        self.assertIn("cohesive", GridProfile(warm).advice())
        self.assertIn("scattered", GridProfile(mixed).advice())
        g = GridProfile(warm)
        self.assertGreater(g.fit(look_of(solid((70, 150, 230)))), g.fit(look_of(solid((90, 40, 20)))))


class TestCoverChoice(unittest.TestCase):
    def test_cover_fits_the_grid_and_weekly_report_is_sent(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        tg = FakeSender()
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        org.grid = GridProfile([look_of(solid((60, 160, 240))) for _ in range(6)])   # warm, bright page
        dark = cv2.imencode(".jpg", solid((90, 40, 20), 200) + np.random.default_rng(1).integers(
            0, 60, (200, 200, 3), dtype=np.uint8))[1].tobytes()
        warm = cv2.imencode(".jpg", solid((60, 160, 240), 200))[1].tobytes()
        from unittest import mock
        with mock.patch("app.media.store.detect_faces", return_value=[]):
            a_dark = org.media.add(dark, "image", activity="activity:z")     # sharper (noise), so first by default
            a_warm = org.media.add(warm, "image", activity="activity:z")
        self.assertEqual(org.media.pick_for_dump("activity:z")[0].id, a_dark.id)
        self.assertEqual(org.social.media_for("activity:z")[0].id, a_warm.id)

        org.social_weekly(NOW)
        texts = [t for _, t, _ in tg.sent]
        self.assertTrue(any("not connected yet" in t and "Page look:" in t for t in texts))
        self.assertIn("Page look", org.latest_social_report)
        from app.wiring_growth import org_context
        self.assertIn("Latest social media report", org_context(org))


class TestBestHour(unittest.TestCase):
    def test_median_hour_of_top_posts(self):
        from app.departments.analyst import best_hour
        posts = [post(i, i, reach=100, likes=5, hour=6) for i in range(1, 4)]           # 06 UTC = 11:30 IST
        posts += [post(i, i, reach=100, likes=50, hour=13) for i in range(4, 7)]        # 13 UTC = 18:30 IST
        self.assertEqual(best_hour(posts), 18)
        self.assertIsNone(best_hour(posts[:3]))


if __name__ == "__main__":
    unittest.main()
