"""Photos to photo dumps: download, store, blur faces, attach to the approval card, show on the dashboard."""
import os
import tempfile
import unittest
from unittest import mock

import cv2
import httpx
import numpy as np

from app.channels.model import InboundMessage
from app.channels.senders import TelegramSender
from app.config import Settings
from app.media import faces
from app.media.store import MediaStore
from app.wiring import build_org
from tests.test_e2e_loop import ENV


def jpeg(seed: int, size=(240, 320)) -> bytes:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, size=(*size, 3), dtype=np.uint8)
    cv2.putText(img, str(seed), (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 3)
    return cv2.imencode(".jpg", img)[1].tobytes()


class PhotoSender:
    """A Telegram stand-in: serves photos by file id, records texts and albums."""
    def __init__(self, files):
        self.files, self.sent, self.albums = files, [], []

    def send(self, to, text, buttons=None):
        self.sent.append((to, text, [b.id for b in (buttons or [])]))

    def send_album(self, to, paths, caption=""):
        self.albums.append((to, list(paths)))

    def download(self, file_id):
        return self.files[file_id]


class TestFaces(unittest.TestCase):
    def test_blur_changes_only_the_face_region(self):
        img = cv2.imdecode(np.frombuffer(jpeg(1), np.uint8), cv2.IMREAD_COLOR)
        out = faces.blur_faces(img, [(100, 60, 60, 60)])
        self.assertFalse(np.array_equal(out[60:120, 100:160], img[60:120, 100:160]))
        self.assertTrue(np.array_equal(out[200:, :], img[200:, :]))

    def test_noise_has_no_faces(self):
        img = cv2.imdecode(np.frombuffer(jpeg(2), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(faces.detect_faces(img), [])

    def test_merge_overlapping_boxes(self):
        self.assertEqual(len(faces._merge([(10, 10, 50, 50), (12, 12, 48, 48), (200, 10, 40, 40)])), 2)


class TestStore(unittest.TestCase):
    def setUp(self):
        self.store = MediaStore(tempfile.mkdtemp())

    def test_dedupe_and_postable(self):
        a = self.store.add(jpeg(3), "image", activity="activity:1")
        b = self.store.add(jpeg(3), "image", activity="activity:1")
        self.assertIs(a, b)
        self.assertEqual(a.faces, 0)
        # No face found is not proof of no face (ADR-0026): approvers see it, nobody can publish it yet.
        self.assertTrue(a.needs_face_check)
        self.assertEqual(a.review_path, a.path)
        self.assertIsNone(a.postable_path)
        a.mark_faces_checked("dhruva")
        self.assertEqual((a.postable_path, a.face_checked_by), (a.path, "dhruva"))

    def test_face_means_only_blurred_copy_is_postable(self):
        with mock.patch("app.media.store.detect_faces", return_value=[(50, 50, 60, 60)]):
            a = self.store.add(jpeg(4), "image", activity="activity:1")
        self.assertEqual(a.faces, 1)
        self.assertEqual(a.review_path, a.blurred_path)          # the card shows the blurred copy, never the original
        self.assertIsNone(a.postable_path)                        # a second face may have been missed
        a.mark_faces_checked("dhruva")
        self.assertNotEqual(a.postable_path, a.path)
        self.assertTrue(os.path.exists(a.postable_path))

    def test_class_consent_for_social_covers_a_missed_face(self):
        a = self.store.add(jpeg(6), "image", activity="activity:1")
        a.consent_scopes = ["social"]
        self.assertFalse(a.needs_face_check)
        self.assertEqual(a.postable_path, a.path)
        a.consent_scopes = ["website"]
        self.assertIsNone(a.postable_path)

    def test_covers_and_reels_inherit_the_check(self):
        a = self.store.add(jpeg(7), "image", activity="activity:1")
        path = os.path.join(self.store.root, "safe", "cover.jpg")
        with open(path, "wb") as fh:
            fh.write(jpeg(8))
        cover = self.store.add_cover(path, "activity:1", face_check="needed")
        self.assertTrue(cover.needs_face_check)
        self.assertIsNone(cover.postable_path)
        self.assertEqual(self.store.pick_for_dump("activity:1"), [a])   # unchecked photos still reach the card

    def test_unreadable_is_never_postable(self):
        a = self.store.add(b"not an image", "image")
        self.assertIsNone(a.postable_path)

    def test_too_large(self):
        with self.assertRaises(ValueError):
            self.store.add(b"x" * (21 * 1024 * 1024), "image")


class TestTelegramMedia(unittest.TestCase):
    def test_download_and_album(self):
        seen = []

        def handler(req):
            seen.append(str(req.url))
            if req.url.path.endswith("/getFile"):
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "photos/f1.jpg"}})
            if "/file/bot" in str(req.url):
                return httpx.Response(200, content=b"JPEGDATA")
            return httpx.Response(200, json={"ok": True})
        s = TelegramSender("123:abc", client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(s.download("FILEID"), b"JPEGDATA")
        path = os.path.join(tempfile.mkdtemp(), "p.jpg")
        with open(path, "wb") as fh:
            fh.write(jpeg(5))
        s.send_album("42", [path])
        self.assertTrue(seen[-1].endswith("/sendMediaGroup"))


class TestPhotoDumpLoop(unittest.TestCase):
    def test_photos_to_card_with_album(self):
        files = {f"f{i}": jpeg(10 + i) for i in range(3)}
        tg = PhotoSender(files)
        env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        d = org.dispatcher
        msg = InboundMessage("telegram", "100", text="session done, 24 students", media_ids=list(files),
                             media_kinds=["image"] * 3)
        with mock.patch("app.media.store.detect_faces", side_effect=[[(40, 40, 50, 50)], [], []]):
            self.assertIn("Confirm 24 students", d.handle(msg))
            org.deliver()
            d.handle(InboundMessage("telegram", "100", text="yes"))
            org.deliver()
        req = org.desk.pending()[0]
        self.assertEqual(len(req.media), 3)
        self.assertIn("Photo dump: 3 photos (1 with faces blurred", req.draft)
        self.assertTrue(tg.albums)
        sent_paths = tg.albums[0][1]
        originals = {a.path for a in org.media.assets.values() if a.faces}
        self.assertFalse(set(sent_paths) & originals)          # never the unblurred original
        self.assertEqual(org.media_pending, [])

        # Restart keeps the media and the card's photos.
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": tg})
        self.assertEqual(len(org2.media.assets), 3)
        self.assertEqual(len(org2.desk.requests[req.id].media), 3)

    def test_dashboard_serves_only_safe_copies_to_team(self):
        from fastapi.testclient import TestClient

        from app.api.main import AppState, Secrets, create_app
        from app.dashboard.auth import DashboardAuth
        from tests.test_dashboard import link_token
        tg = PhotoSender({})
        env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        with mock.patch("app.media.store.detect_faces", return_value=[(40, 40, 50, 50)]):
            a = org.media.add(jpeg(20), "image", activity="activity:x")
        state = AppState(Secrets("t", None, None), org.dispatcher, outbox=org.outbox, auth=DashboardAuth("s"),
                         base_url="https://os.example.test", org=org)
        c = TestClient(create_app(state), base_url="https://testserver")
        self.assertEqual(c.get(f"/dashboard/media/{a.id}").status_code, 401)
        reply = org.dispatcher.handle(InboundMessage("telegram", "100", text="dashboard"))
        c.get(f"/dashboard/login?t={link_token(reply)}")
        r = c.get(f"/dashboard/media/{a.id}")
        self.assertEqual(r.status_code, 200)
        with open(a.blurred_path, "rb") as fh:
            self.assertEqual(r.content, fh.read())
        self.assertEqual(c.get("/dashboard/media/nope").status_code, 404)


class TestPhotoBatches(unittest.TestCase):
    def test_batch_attaches_to_pending_report_with_one_ack(self):
        files = {f"b{i}": jpeg(120 + i) for i in range(5)}
        tg = PhotoSender(files)
        env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        d = org.dispatcher
        self.assertIn("Confirm 24 students", d.handle(InboundMessage("telegram", "100", text="session done, 24 kids")))
        replies = [d.handle(InboundMessage("telegram", "100", media_ids=[f], media_kinds=["image"])) for f in files]
        self.assertEqual(replies[0], "Got the photos: they're added to this session.")
        self.assertEqual(replies[1:], [None] * 4)
        with mock.patch("app.media.store.detect_faces", return_value=[]):
            self.assertIn("Confirmed with 24 students", d.handle(InboundMessage("telegram", "100", text="yes")))
        req = org.desk.pending()[0]
        self.assertEqual(len(req.media), 5)
        self.assertEqual(len(d.activities), 1)                          # one session, not six

    def test_photos_soon_after_confirming_join_that_session(self):
        tg = PhotoSender({"late": jpeg(130)})
        env = dict(ENV, AOS_NO_ROUTER="1", BRAND_COVERS="0", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": tg})
        d = org.dispatcher
        d.handle(InboundMessage("telegram", "100", text="session done, 24 kids"))
        d.handle(InboundMessage("telegram", "100", text="yes"))
        self.assertIn("added to this session", d.handle(InboundMessage("telegram", "100", media_ids=["late"],
                                                                       media_kinds=["image"])))
        self.assertEqual(len(d.activities), 1)
        self.assertEqual(org.media_pending[0]["activity"], f"activity:{d.activities[0].id}")


if __name__ == "__main__":
    unittest.main()
