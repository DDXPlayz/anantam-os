"""Class consent: faces only with an explicit confirmation, per platform scope, withdrawable, gate-checked."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

from app.channels.model import InboundMessage
from app.config import Settings
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


class TestClassConsent(unittest.TestCase):
    def setUp(self):
        files = {f"f{i}": jpeg(70 + i) for i in range(2)}
        self.tg = PhotoSender(files)
        self.env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        self.patch = mock.patch("app.media.store.detect_faces", return_value=[(30, 30, 40, 40)])
        self.patch.start()
        self.say("session done, 22 students", media=list(files))
        self.say("yes")

    def tearDown(self):
        self.patch.stop()

    def say(self, text, chat="100", media=None):
        msg = InboundMessage("telegram", chat, text=text, media_ids=media or [],
                             media_kinds=["image"] * len(media or []))
        r = self.org.dispatcher.handle(msg)
        self.org.deliver()
        return r

    def test_blurred_until_consent_then_faces_with_gate_check(self):
        first = self.org.desk.pending()[0]
        self.assertIn("faces blurred", first.draft)
        assets = [self.org.media.assets[m] for m in first.media]
        self.assertTrue(all(a.review_path == a.blurred_path for a in assets))
        self.assertTrue(all(a.postable_path is None for a in assets))      # not until someone checks (ADR-0026)

        self.assertIn("Only the founder", self.say("consent: last session | social", chat="200"))
        r = self.say("consent: last session | social")
        self.assertIn("EVERY student", r)
        r = self.say("yes")
        self.assertIn("version showing faces is now waiting", r)
        self.assertTrue(all(a.postable_path == a.path for a in assets))
        second = [r for r in self.org.desk.pending() if "showing faces" in r.draft][0]
        self.assertTrue(second.action.people_in_media[0].startswith("class:"))

        # Withdrawn before approval: the gate blocks the face-showing version.
        self.assertIn("Withdrawn", self.say("consent withdrawn: last session"))
        self.assertTrue(all(a.review_path == a.blurred_path and a.needs_face_check for a in assets))
        self.assertIn("checked for faces", self.org.desk.handle_button("dhruva", f"approve:{second.id}"))
        reply = self.org.desk.handle_button("dhruva", f"facesok:{second.id}")
        self.assertIn("can't go out yet", reply)
        self.assertIn("no media permission", reply)

    def test_website_only_consent_keeps_social_blurred(self):
        self.say("consent: last session | website")
        self.say("yes")
        a = self.org.media.assets[self.org.desk.pending()[0].media[0]]
        self.assertEqual(a.review_path, a.blurred_path)
        self.assertTrue(a.needs_face_check)                    # website consent doesn't cover social

    def test_no_keeps_blur(self):
        self.say("consent: last session | social")
        self.assertIn("stay blurred", self.say("no"))
        self.assertIsNone(self.org.facts.current(f"activity:{self.org.dispatcher.activities[0].id}", "consent"))

    def test_consent_survives_restart(self):
        self.say("consent: last session | social")
        self.say("yes")
        self.org.save_state()
        org2 = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        a = next(iter(org2.media.assets.values()))
        self.assertEqual(a.postable_path, a.path)
        self.assertIn(f"class:{org2.dispatcher.activities[0].id}", org2.gate.consents)

    def test_unknown_session(self):
        other = datetime.now() - timedelta(days=40)             # never the day of the session in setUp, which is today
        self.assertIn("Which session", self.say(f"consent: {other.day}/{other.month} | social"))


if __name__ == "__main__":
    unittest.main()
