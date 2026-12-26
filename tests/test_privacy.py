"""Children's photos: originals with faces expire, and a session's photos can be deleted on request."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from app.channels.model import InboundMessage
from app.config import Settings
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


class TestPrivacy(unittest.TestCase):
    def setUp(self):
        files = {f"f{i}": jpeg(100 + i) for i in range(2)}
        self.tg = PhotoSender(files)
        self.env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        with mock.patch("app.media.store.detect_faces", return_value=[(30, 30, 40, 40)]):
            self.say("session done, 22 students", media=list(files))
            self.say("yes")

    def say(self, text, chat="100", media=None):
        r = self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text, media_ids=media or [],
                                                     media_kinds=["image"] * len(media or [])))
        self.org.deliver()
        return r

    def test_originals_with_faces_expire_blurred_copies_stay(self):
        assets = list(self.org.media.assets.values())
        originals = [a.path for a in assets]
        self.assertEqual(self.org.media.purge_originals(datetime.now(timezone.utc) + timedelta(days=30), 90), 0)
        self.assertEqual(self.org.media.purge_originals(datetime.now(timezone.utc) + timedelta(days=91), 90), 2)
        self.assertTrue(all(not os.path.exists(p) for p in originals))
        self.assertTrue(all(a.review_path and os.path.exists(a.review_path) for a in assets))

    def test_consented_originals_kept(self):
        self.say("consent: last session | social")
        self.say("yes")
        self.assertEqual(self.org.media.purge_originals(datetime.now(timezone.utc) + timedelta(days=91), 90), 0)

    def test_delete_on_request(self):
        req = self.org.desk.pending()[0]
        files = [p for a in self.org.media.assets.values() for p in (a.path, a.blurred_path) if p]
        self.assertIn("Only the founder", self.say("delete photos: last session", chat="200"))
        r = self.say("delete photos: last session")
        self.assertIn("Deleted 2 file(s)", r)                       # 2 photos (originals and blurred copies)
        self.assertEqual(self.org.media.assets, {})
        self.assertTrue(all(not os.path.exists(p) for p in files))
        self.assertEqual(req.status.value, "rejected")             # drafts using them are withdrawn
        self.org.save_state()
        org2 = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        self.assertEqual(org2.media.assets, {})                     # stays deleted after a restart

    def test_delete_after_posting_creates_takedown_job(self):
        req = self.org.desk.pending()[0]
        self.org.desk.handle_button("asha", f"facesok:{req.id}")         # looked at the photos, then approved
        self.org.deliver()
        r = self.say("delete photos: last session")
        self.assertIn("1 published post(s) used them", r)
        self.assertTrue(any(h.title == "Take down posts with deleted photos" for h in self.org.handoffs.active()))


if __name__ == "__main__":
    unittest.main()
