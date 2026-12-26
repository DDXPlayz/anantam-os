"""Face checks (ADR-0026): "no face found" is never treated as safe for the team's photos.

YuNet finds faces whenever its model file is installed, Haar only when it isn't (and the founder is told). Photos,
and the covers, reels and studio boards made from them, can't be published until an approver taps "Faces checked".
"""
import hashlib
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import numpy as np

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.facts import Fact, Sensitivity
from app.gate.outbound import OutboundAction
from app.media import faces
from app.media.store import NEEDED
from app.wiring import build_org
from app.wiring_consent import apply_consents
from app.wiring_media import media_from
from app.workflows.approvals import ApprovalStatus, card_buttons
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg


def org_with_photos(n=2, boxes=None):
    files = {f"f{i}": jpeg(300 + i) for i in range(n)}
    tg = PhotoSender(files)
    env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    org = build_org(Settings(), env=env, senders={"telegram": tg})
    with mock.patch("app.media.store.detect_faces", return_value=boxes or []):
        org.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 20 students",
                                             media_ids=list(files), media_kinds=["image"] * n))
        org.deliver()
        org.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
        org.deliver()
    return org, tg, env


class FaceFinder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"FACE_MODEL_DIR": self.dir})
        self.env.start()
        faces.reset_finder()

    def tearDown(self):
        self.env.stop()
        faces.reset_finder()

    def install(self, data=b"onnx-model-bytes", lock_digest=None):
        with open(os.path.join(self.dir, faces.YUNET), "wb") as fh:
            fh.write(data)
        digest = lock_digest or hashlib.sha256(data).hexdigest()
        with open(os.path.join(self.dir, "MODELS.sha256"), "w") as fh:
            fh.write(f"{digest}  {faces.YUNET}\n{'0' * 64}  face_recognition_sface_2021dec.onnx\n")

    def test_without_the_model_haar_is_the_fallback_and_says_why(self):
        name, why = faces.finder()
        self.assertEqual(name, "haar")
        self.assertIn("not installed", why)
        with mock.patch.object(faces, "_detect_haar", return_value=[(1, 2, 3, 4)]) as haar:
            self.assertEqual(faces.detect_faces(np.zeros((50, 50, 3), np.uint8)), [(1, 2, 3, 4)])
        haar.assert_called_once()

    def test_a_model_that_does_not_match_its_lock_is_refused(self):
        self.install(lock_digest="f" * 64)
        self.assertEqual(faces.finder()[0], "haar")
        self.assertIn("does not match", faces.finder()[1])

    def test_yunet_is_used_on_every_path_when_installed(self):
        self.install()

        class Det:
            def setInputSize(self, size):
                self.size = size

            def detect(self, img):
                return 1, np.array([[10, 20, 30, 40] + [0] * 10 + [0.7]], np.float32)

        made = []
        create = mock.Mock(side_effect=lambda *a: made.append(a) or Det())
        with mock.patch.object(faces.cv2, "FaceDetectorYN", mock.Mock(create=create), create=True), \
                mock.patch.object(faces, "_detect_haar") as haar:
            self.assertEqual(faces.finder(), ("yunet", ""))
            big = np.zeros((3200, 2400, 3), np.uint8)                    # scaled down to look, boxes scaled back
            self.assertEqual(faces.detect_faces(big), [(20, 40, 60, 80)])
        haar.assert_not_called()
        self.assertEqual(made[0][3], faces.YUNET_SCORE)


class MediaChecks(unittest.TestCase):
    def test_new_photos_need_a_check_and_it_survives_a_restart(self):
        org, _, env = org_with_photos()
        assets = list(org.media.assets.values())
        self.assertTrue(assets and all(a.face_check == NEEDED and a.postable_path is None for a in assets))
        assets[0].mark_faces_checked("dhruva")
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": PhotoSender({})})
        again = org2.media.assets[assets[0].id]
        self.assertEqual((again.face_checked_by, again.postable_path), ("dhruva", again.path))
        self.assertIsNone(org2.media.assets[assets[1].id].postable_path)

    def test_records_saved_before_face_checks_need_one(self):
        base = {"sha256": "x", "kind": "image", "path": "/m/original/x.jpg", "faces": 0,
                "created_at": datetime.now(timezone.utc), "id": "a1"}
        self.assertEqual(media_from(base).face_check, NEEDED)
        board = media_from(dict(base, source="cover", path="/m/safe/studio-d1-1-1.jpg"))
        self.assertEqual((board.source, board.face_check), ("studio", NEEDED))
        self.assertEqual(media_from(dict(base, source="cover", path="/m/safe/win-abc.jpg")).face_check, "")


class ApprovalCard(unittest.TestCase):
    def setUp(self):
        self.org, self.tg, _ = org_with_photos()
        self.card = self.org.desk.pending()[0]

    def test_the_card_asks_for_the_face_check(self):
        self.assertTrue(self.org.desk.unchecked_faces(self.card))
        sent = [s for s in self.tg.sent if s[2] and s[2][0].startswith("facesok:")]
        self.assertTrue(sent)
        self.assertIn("Face check", sent[0][1])
        self.assertTrue(self.tg.albums)                    # the approver sees the photos before checking
        self.assertEqual([b.id.split(":")[0] for b in card_buttons(self.card, check_faces=True)],
                         ["facesok", "changes", "reject"])

    def test_plain_approve_is_refused_until_the_check(self):
        reply = self.org.desk.handle_button("dhruva", f"approve:{self.card.id}")
        self.assertIn("checked for faces", reply)
        self.assertEqual(self.card.status, ApprovalStatus.PENDING)
        self.assertTrue(all(self.org.media.assets[m].postable_path is None for m in self.card.media))
        self.assertTrue(any(a.action == "approval.approve" and a.result == "refused" for a in self.org.audit.entries()))

    def test_faces_checked_approves_and_records_who_looked(self):
        self.org.desk.handle_button("dhruva", f"facesok:{self.card.id}")
        self.assertEqual(self.card.status, ApprovalStatus.APPROVED)
        for m in self.card.media:
            a = self.org.media.assets[m]
            self.assertEqual((a.face_checked_by, a.postable_path), ("dhruva", a.path))
        self.assertTrue(any(a.action == "media.faces_checked" for a in self.org.audit.entries()))

    def test_someone_who_cannot_approve_cannot_check(self):
        self.org.desk.handle_button("ravi", f"facesok:{self.card.id}")
        self.assertTrue(self.org.desk.unchecked_faces(self.card))

    def test_a_standing_approval_never_skips_the_check(self):
        self.org.desk.autopilot = lambda r: "dhruva"
        media = list(self.card.media)
        out = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Again", "ai:social", media=media)
        self.assertEqual(out.request.status, ApprovalStatus.PENDING)


class StudioBoards(unittest.TestCase):
    def test_a_board_showing_consented_faces_is_served_only_while_consent_covers_it(self):
        org, _, _ = org_with_photos(1)
        activity = org.dispatcher.activities[0].id
        path = os.path.join(str(org.media.root), "safe", "studio-d1-1-1.jpg")
        with open(path, "wb") as fh:
            fh.write(jpeg(400))
        board = org.media.add_cover(path, None, face_check=NEEDED, source="studio",
                                    consent_keys=[f"class:{activity}"])
        apply_consents(org)
        self.assertEqual(board.faces, 1)                       # not "faces: 0": it shows faces
        self.assertIsNone(board.review_path)                   # no consent yet: nobody is shown it, nothing posts it
        f = org.facts.add(Fact(subject=f"activity:{activity}", kind="consent", value={"scopes": ["social"]},
                               source="chat:dhruva", writer="dhruva", sensitivity=Sensitivity.PARTICIPANT))
        org.facts.verify(f.id, by="dhruva", human=True)
        apply_consents(org)
        self.assertTrue(board.shows_faces)
        self.assertEqual(board.review_path, path)
        self.assertIsNone(board.postable_path)                 # consent never stands in for a board's check
        board.mark_faces_checked("dhruva")
        self.assertEqual(board.postable_path, path)
        org.facts.retract(org.facts.current(f"activity:{activity}", "consent").id, "dhruva")
        apply_consents(org)
        self.assertIsNone(board.postable_path)


class FounderWarning(unittest.TestCase):
    def test_founder_is_told_when_photos_are_handled_without_yunet(self):
        from app.wiring_ops import health_issues
        org, _, _ = org_with_photos(1)
        now = datetime.now(timezone.utc)
        with mock.patch("app.media.faces.finder", return_value=("haar", "models/face/x.onnx is not installed")):
            self.assertIn("Haar", health_issues(org, now)["faces"])
        with mock.patch("app.media.faces.finder", return_value=("yunet", "")):
            self.assertNotIn("faces", health_issues(org, now))


if __name__ == "__main__":
    unittest.main()
