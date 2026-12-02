"""Reel drafts: real H.264 encode (small size for speed), queued from photo dumps, posted by a person with a sound."""
import os
import tempfile
import unittest
from unittest import mock

import cv2

from app.channels.model import InboundMessage
from app.config import Settings
from app.media.reel import cover_crop, make_reel
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


class VideoSender(PhotoSender):
    def __init__(self, files):
        super().__init__(files)
        self.videos = []

    def send_video(self, to, path, caption=""):
        self.videos.append((to, path))


class TestEncode(unittest.TestCase):
    def test_make_reel_is_a_real_vertical_video(self):
        d = tempfile.mkdtemp()
        paths = []
        for i in range(3):
            p = os.path.join(d, f"{i}.jpg")
            with open(p, "wb") as fh:
                fh.write(jpeg(40 + i))
            paths.append(p)
        out = make_reel(paths, os.path.join(d, "r.mp4"), width=108, height=192, fps=10, per_photo=1.0)
        cap = cv2.VideoCapture(out)
        self.assertTrue(cap.isOpened())
        self.assertEqual((int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))),
                         (108, 192))
        self.assertGreaterEqual(int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), 28)
        cap.release()

    def test_needs_two_photos(self):
        with self.assertRaises(ValueError):
            make_reel([], os.path.join(tempfile.mkdtemp(), "r.mp4"))

    def test_cover_crop_fills_frame(self):
        import numpy as np
        img = np.zeros((100, 300, 3), np.uint8)
        self.assertEqual(cover_crop(img, 90, 160, 1.05).shape, (160, 90, 3))


class TestReelLoop(unittest.TestCase):
    def run_loop(self, env_extra=None, n_photos=4):
        files = {f"f{i}": jpeg(50 + i) for i in range(n_photos)}
        tg = VideoSender(files)
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), **(env_extra or {}))
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        with mock.patch("app.media.store.detect_faces", return_value=[]):
            org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 30 students",
                                                 media_ids=list(files), media_kinds=["image"] * n_photos))
            org.deliver()
            org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
            org.deliver()
        return org, tg

    def test_reel_card_and_trending_sound_job(self):
        org, tg = self.run_loop()
        self.assertEqual(len(org.reel_queue), 1)
        self.assertEqual(org.render_reels(size=(108, 192)), 1)
        reel_req = [r for r in org.desk.pending() if r.draft.startswith("Reel draft")][0]
        self.assertIn("no music yet", reel_req.draft)
        self.assertTrue(tg.videos)                                    # approvers see the actual video
        org.desk.handle_button("asha", f"approve:{reel_req.id}")
        org.deliver()
        h = [h for h in org.handoffs.active() if h.source == f"post:{reel_req.id}"][0]
        self.assertEqual(h.title, "Post this reel with a trending sound")
        self.assertTrue(any("Trending" in s for s in h.steps))
        self.assertFalse(h.copy[0][1].startswith("Reel draft"))       # just the caption

    def test_reel_stays_manual_even_with_instagram_connected(self):
        org, tg = self.run_loop({"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "t", "DASHBOARD_SECRET": "s",
                                 "PUBLIC_BASE_URL": "https://os.example.test"})
        org.render_reels(size=(108, 192))
        reel_req = [r for r in org.desk.pending() if r.draft.startswith("Reel draft")][0]
        org.desk.handle_button("dhruva", f"approve:{reel_req.id}")
        self.assertEqual(org.publisher.published[reel_req.id], "manual")

    def test_few_photos_no_reel(self):
        org, tg = self.run_loop(n_photos=3)
        self.assertEqual(org.reel_queue, [])


if __name__ == "__main__":
    unittest.main()
