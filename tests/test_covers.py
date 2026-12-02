"""Brand covers: right size, brand colour band, made from the face-safe photo, Claude's title when grounded."""
import os
import tempfile
import unittest
from unittest import mock

from PIL import Image

from app.channels.model import InboundMessage
from app.config import Settings
from app.media.cover import SIZE, BrandKit, make_cover
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


class TestCoverImage(unittest.TestCase):
    def test_size_and_brand_band(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "p.jpg")
        with open(src, "wb") as fh:
            fh.write(jpeg(90))
        out = make_cover(src, "28 young engineers at work", "02 Dec 2026 · Anantam", os.path.join(d, "c.jpg"),
                         BrandKit(primary="#FF0000"))
        img = Image.open(out).convert("RGB")
        self.assertEqual(img.size, SIZE)
        r, g, b = img.getpixel((10, SIZE[1] - 10))                 # bottom band corner: brand red over photo
        self.assertGreater(r, 180)
        self.assertLess(g, 90)


class TestCoverFlow(unittest.TestCase):
    def build(self, extra=None):
        files = {f"f{i}": jpeg(91 + i) for i in range(2)}
        tg = PhotoSender(files)
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), **(extra or {}))
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        return org, files

    def report(self, org, files):
        with mock.patch("app.media.store.detect_faces", return_value=[(30, 30, 40, 40)]):
            org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 28 students",
                                                 media_ids=list(files), media_kinds=["image", "image"]))
            org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))

    def test_cover_first_from_blurred_photo(self):
        org, files = self.build()
        with mock.patch("app.wiring_media.make_cover", wraps=__import__("app.media.cover", fromlist=["x"]).make_cover
                        ) as mc:
            self.report(org, files)
        req = org.desk.pending()[0]
        cover = org.media.assets[req.media[0]]
        self.assertEqual((cover.source, cover.faces), ("cover", 0))
        self.assertEqual(len(req.media), 3)                         # cover + the 2 photos
        src_used = mc.call_args[0][0]
        self.assertIn("blurred", src_used)                          # never the face-showing original
        self.assertEqual(mc.call_args[0][1], "28 young engineers at work")
        self.assertEqual(org.reel_queue, [])                        # 2 real photos: no reel

    def test_claude_cover_title_used_only_when_grounded(self):
        org, files = self.build({"SOCIAL_WRITER": "claude"})
        self.report(org, files)
        job = org.lane.claim_next()
        self.assertIn("COVER:", job.instructions)
        def fake_cover(src, title, sub, out, kit):
            with open(out, "wb") as fh:
                fh.write(jpeg(1))
            return out
        with mock.patch("app.wiring_media.make_cover", side_effect=fake_cover) as mc:
            org.lane.complete(job.id, "INSTAGRAM:\n28 students raced today. #STEM\n\nCOVER:\nRace day for 28 makers")
        self.assertEqual(mc.call_args[0][1], "Race day for 28 makers")

    def test_covers_can_be_switched_off(self):
        org, files = self.build({"BRAND_COVERS": "0"})
        self.report(org, files)
        self.assertEqual(len(org.desk.pending()[0].media), 2)


if __name__ == "__main__":
    unittest.main()
