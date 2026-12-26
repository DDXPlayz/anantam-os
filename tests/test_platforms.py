"""D6 and D10: reels with trending audio attached automatically, plus Facebook and YouTube cross-posting."""
import json
import unittest
from urllib.parse import parse_qs

import httpx

from app.departments.platforms import FacebookPage, YouTubeShorts
from app.departments.publisher import InstagramError, InstagramPublisher
from tests import test_reels

TRACKS = [{"audio_id": "short1", "title": "Tiny", "duration_in_ms": 3000, "audio_type": "music"},
          {"audio_id": "a77", "title": "Build Day", "display_artist": "Shuba", "duration_in_ms": 60000,
           "audio_type": "music", "on_platform_audio_preview_link": "https://www.instagram.com/reels/audio/a77"}]


def graph(calls, statuses=("IN_PROGRESS", "FINISHED")):
    left = list(statuses)

    def handler(request):
        path = request.url.path
        if request.method == "GET" and path.endswith("/ig_audio"):
            calls.append(("audio", dict(request.url.params)))
            return httpx.Response(200, json={"audio": TRACKS})
        if request.method == "GET":
            calls.append(("status", path))
            return httpx.Response(200, json={"status_code": left.pop(0) if left else "FINISHED"})
        data = parse_qs(request.content.decode())
        calls.append((path, data))
        return httpx.Response(200, json={"id": f"id{len(calls)}"})
    return httpx.Client(transport=httpx.MockTransport(handler))


class Instagram(unittest.TestCase):
    def test_reel_with_audio_waits_for_processing(self):
        calls, waits = [], []
        ig = InstagramPublisher("17", "tok", login="facebook", client=graph(calls), sleep=waits.append)
        self.assertEqual(ig.host, "graph.facebook.com")
        self.assertEqual([t["audio_id"] for t in ig.trending_audio()], ["short1", "a77"])
        self.assertNotIn("search_query", calls[0][1])                   # no query = trending
        post = ig.publish_reel("https://os.example/m/r", "Caption", "a77")
        create = [c for c in calls if c[0].endswith("/17/media")][0][1]
        self.assertEqual(create["media_type"], ["REELS"])
        self.assertEqual(json.loads(create["audio_configuration"][0])["audio_id"], "a77")
        self.assertEqual(len(waits), 1)                                 # one IN_PROGRESS poll
        self.assertTrue(post.startswith("id"))

    def test_instagram_login_has_no_audio(self):
        ig = InstagramPublisher("17", "tok", login="instagram", client=graph([]))
        self.assertFalse(ig.audio_ready)
        self.assertEqual(ig.trending_audio(), [])

    def test_processing_error(self):
        ig = InstagramPublisher("17", "tok", login="facebook", client=graph([], ("ERROR",)), sleep=lambda s: None)
        with self.assertRaises(InstagramError):
            ig.publish_reel("https://x/v", "c", "a77")


class Facebook(unittest.TestCase):
    def test_multi_photo_post(self):
        calls = []
        fb = FacebookPage("99", "ptok", client=graph(calls))
        fb.publish(["https://x/1", "https://x/2"], "Hello")
        paths = [c[0] for c in calls]
        self.assertEqual(paths, ["/v23.0/99/photos", "/v23.0/99/photos", "/v23.0/99/feed"])
        self.assertEqual(calls[0][1]["published"], ["false"])
        self.assertEqual(json.loads(calls[2][1]["attached_media[1]"][0])["media_fbid"], "id2")

    def test_video(self):
        calls = []
        FacebookPage("99", "ptok", client=graph(calls)).publish(["https://x/v.mp4"], "Reel", video=True)
        self.assertEqual(calls[0][0], "/v23.0/99/videos")


class YouTube(unittest.TestCase):
    def test_resumable_upload_private_until_audited(self):
        seen = []

        def handler(request):
            seen.append((request.method, request.url.host, request.url.path))
            if request.url.host == "oauth2.googleapis.com":
                return httpx.Response(200, json={"access_token": "at"})
            if request.method == "POST":
                body = json.loads(request.content)
                seen.append(("meta", body))
                return httpx.Response(200, headers={"location": "https://upload.example/session1"})
            return httpx.Response(200, json={"id": "yt123"})
        import os
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "r.mp4")
        with open(path, "wb") as fh:
            fh.write(b"fake video")
        yt = YouTubeShorts("cid", "secret", "refresh", client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(yt.upload(path, "Build day at school\nmore"), "yt123")
        meta = [s for s in seen if s[0] == "meta"][0][1]
        self.assertEqual(meta["status"]["privacyStatus"], "private")
        self.assertTrue(meta["snippet"]["title"].endswith("#Shorts"))
        self.assertEqual(YouTubeShorts.metadata("x", True)["status"]["privacyStatus"], "public")


class FakePlatform:
    def __init__(self, name):
        self.name, self.configured, self.audited, self.posts = name, True, False, []

    def publish(self, urls, caption, video=False):
        self.posts.append((urls, video))
        return "fb1"

    def upload(self, path, caption):
        self.posts.append((path, caption))
        return "yt1"


class ReelEndToEnd(test_reels.TestReelLoop):
    """Reuses the reel loop (its tests run in test_reels; these are new ones)."""

    def connected(self):
        org, tg = self.run_loop({"IG_USER_ID": "17", "IG_ACCESS_TOKEN": "t", "IG_LOGIN": "facebook",
                                 "DASHBOARD_SECRET": "s", "PUBLIC_BASE_URL": "https://os.example.test"})
        calls = []
        org.publisher.instagram = InstagramPublisher("17", "t", login="facebook", client=graph(calls),
                                                     sleep=lambda s: None)
        org.publisher.facebook, org.publisher.youtube = FakePlatform("facebook"), FakePlatform("youtube")
        return org, calls

    def test_reel_posts_itself_with_trending_audio_and_cross_posts(self):
        org, calls = self.connected()
        org.render_reels(size=(108, 192))
        req = [r for r in org.desk.pending() if r.draft.startswith("Reel draft")][0]
        self.assertIn("trending sound attached automatically: Build Day by Shuba", req.draft)
        self.assertIn("also to Facebook and YouTube Shorts", req.draft)
        org.desk.handle_button("dhruva", f"facesok:{req.id}")          # made from photos: the face check (ADR-0026)
        org.deliver()
        self.assertNotEqual(org.publisher.published[req.id], "manual")
        create = [c for c in calls if c[0].endswith("/17/media")][0][1]
        self.assertEqual(json.loads(create["audio_configuration"][0])["audio_id"], "a77")
        self.assertEqual(org.publisher.cross[req.id], {"facebook": "fb1", "youtube": "yt1"})
        self.assertTrue(org.publisher.facebook.posts[0][1])                     # posted as a video
        h = [h for h in org.handoffs.active() if h.source == f"youtube:{req.id}"]
        self.assertEqual(len(h), 1)                                             # one tap: make it public
        self.assertIn("studio.youtube.com/video/yt1", h[0].link)



for _name in [n for n in dir(test_reels.TestReelLoop) if n.startswith("test_")]:
    setattr(ReelEndToEnd, _name, None)                                          # don't rerun inherited tests

if __name__ == "__main__":
    unittest.main()
