"""Designs people upload themselves (ADR-0034): checked, shown as they will go out, approved by the founder, scheduled.
Drawn pictures and generated video only; nothing is posted."""
import io
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import cv2
import imageio_ffmpeg
import numpy as np
from PIL import Image

from app.access.permissions import TEMPLATES
from app.departments.publisher import caption_of
from app.studio.own import OwnDesigns
from tests.test_studio import Base

_clips: dict = {}


def picture(w=1080, h=1350, colour=(150, 20, 30), fmt="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, fmt)
    return buf.getvalue()


def video(seconds=4, w=270, h=480, codec="libx264", sound=True, ext=".mp4") -> bytes:
    key = (seconds, w, h, codec, sound, ext)
    if key not in _clips:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / f"v{ext}"
            cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                   f"testsrc=size={w}x{h}:rate=10:duration={seconds}"]
            cmd += ["-f", "lavfi", "-i", f"sine=duration={seconds}", "-c:a", "aac"] if sound else []
            subprocess.run([*cmd, "-metadata", "location=+28.6+77.2/", "-c:v", codec, "-pix_fmt", "yuv420p", str(out)],
                           check=True)
            _clips[key] = out.read_bytes()
    return _clips[key]


class OwnBase(Base):
    pack = False

    def setUp(self):
        super().setUp()
        self.org.dispatcher.team["telegram:400"] = "meera"
        self.org.access.apply_template("meera", "designer", "dhruva")

    def up(self, data, name="design.png", code=200):
        r = self.c.put("/api/v1/studio/own/upload", params={"name": name}, content=data, headers=self.h)
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def own(self, *files, **body):
        ids = [self.up(data, name)["id"] for data, name in files or [(picture(), "design.png")]]
        d = self.post("/own", {"files": ids, "title": "Kite day poster", "caption": "Come and fly one.", **body})
        self.s.studio.drain()
        return self.see(d["id"])

    def board(self, d, i=0):
        r = self.c.get("/api/v1/studio/boards/" + d["boards"][i])
        self.assertEqual(r.status_code, 200)
        return Image.open(io.BytesIO(r.content))

    @staticmethod
    def later(hours=48):
        return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0)


class TestOwnDesigns(OwnBase):
    def test_a_designers_post_waits_for_the_founder_then_goes_out_on_time(self):
        self.sign_in("meera")
        at = self.later()
        d = self.own(post_at=at.isoformat())
        self.assertEqual((d["stage"], d["own"], d["maker"], d["mine"], len(d["boards"])),
                         ("ready", True, "meera", True, 1))
        self.assertEqual(self.board(d).size, (1080, 1350))
        sent = self.post(f"/drafts/{d['id']}/submit")
        self.assertEqual((sent["stage"], sent["can_approve"]), ("waiting", False))
        r = self.org.desk.requests[sent["request"]]
        self.assertEqual((r.action.tier, r.needs, r.drafted_by), (3, "decisions.founder", "studio:meera"))
        self.assertIn("Uploaded design by Meera: Kite day poster", r.draft)
        self.assertEqual(caption_of(r.draft), "Come and fly one.")
        for person in ("meera", "asha"):                       # neither the designer nor the social lead can let it out
            self.assertIn("can't approve", self.org.desk.handle_button(person, f"facesok:{r.id}"))
        self.assertIn("checked for faces", self.org.desk.handle_button("dhruva", f"approve:{r.id}"))
        self.org.desk.handle_button("dhruva", f"facesok:{r.id}")
        self.assertEqual(self.see(d["id"])["stage"], "planned")
        self.org.publish_planned(at - timedelta(minutes=5))
        self.assertNotIn(r.id, self.org.publisher.published)
        self.org.publish_planned(at + timedelta(minutes=5))
        self.assertEqual(self.org.publisher.published[r.id], "manual")
        self.org.deliver()
        self.assertTrue([t for to, t, _ in self.tg.sent if to == "400" and "Dhruva approved" in t])

    def test_no_standing_approval_ever_covers_one(self):
        from app.workflows.autonomy import lane_of
        d = self.own()
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.assertIsNone(lane_of(self.org.desk.requests[rid].action))
        self.assertEqual(self.org.desk.requests[rid].status.value, "pending")

    def test_a_designer_sees_no_childrens_photos_and_changes_only_their_own(self):
        self.drop(1)
        mine = self.own()
        house = self.draft()
        self.sign_in("meera")
        for url in ("/photos", "/events", "/people"):
            self.get(url, code=403)
        self.post("/drafts", {"brief": "x"}, code=403)
        for d in (mine, house):
            self.assertFalse(self.see(d["id"])["mine"])
            self.post(f"/drafts/{d['id']}", {"caption": "mine now"}, code=403)
            for verb in ("submit", "back", "delete"):
                self.post(f"/drafts/{d['id']}/{verb}", code=403)
        self.assertEqual(self.get("/overview")["can"], {"draft": False, "upload": True, "manage": False, "teach": False,
                                                        "review": False})
        self.sign_in("ravi")                                     # a volunteer only looks
        self.up(picture(), code=403)
        self.post("/own", {"files": [], "title": "x"}, code=403)

    def test_nobody_can_use_a_file_someone_else_uploaded(self):
        f = self.up(picture())
        self.sign_in("meera")
        self.post("/own", {"files": [f["id"]], "title": "x"}, code=409)
        self.post("/own", {"files": ["../../library"], "title": "x"}, code=409)

    def test_several_pictures_keep_their_order_and_take_the_first_ones_shape(self):
        d = self.own((picture(1080, 1080, (200, 0, 0)), "a.png"), (picture(1080, 1350, (0, 200, 0), "JPEG"), "b.jpg"))
        self.assertEqual((d["kind"], len(d["boards"])), ("dump", 2))
        self.assertEqual([self.board(d, i).size for i in (0, 1)], [(1080, 1080)] * 2)
        self.assertTrue(any("cut to fit Instagram" in c["says"] for c in d["checks"]))
        ids = [f["id"] for f in d["files"]]
        self.post(f"/drafts/{d['id']}", {"files": ids[::-1]})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertGreater(self.board(d).getpixel((500, 500))[1], 150)
        self.post(f"/drafts/{d['id']}", {"channel": "linkedin"})      # only Instagram cuts
        self.s.studio.drain()
        self.assertEqual(self.board(self.see(d["id"]), 1).size, (1080, 1080))
        self.assertEqual(self.board(self.see(d["id"]), 0).size, (1080, 1350))

    def test_a_video_goes_out_with_its_own_sound_and_without_its_location(self):
        d = self.own((video(ext=".mov"), "reel.mov"))
        self.assertEqual((d["kind"], d["stage"]), ("reel", "ready"))
        got = self.c.get("/api/v1/studio/boards/" + d["video"])
        self.assertEqual(got.headers["content-type"], "video/mp4")
        self.assertNotIn(b"+28.6", got.content)
        ig = self.org.publisher.instagram
        ig.user_id, ig.token = "1", "t"
        self.org.publisher.public_url = lambda m: f"https://x.example/{m}"
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        with mock.patch.object(ig, "publish_reel", return_value="up1") as up:
            self.org.desk.handle_button("dhruva", f"facesok:{rid}")
        self.assertEqual((up.call_args.args[1], up.call_args.args[2]), ("Come and fly one.", None))
        self.assertEqual(self.org.publisher.published[rid], "up1")

    def test_by_hand_a_finished_video_needs_no_trending_sound(self):
        d = self.own((video(), "reel.mp4"))
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.handle_button("dhruva", f"facesok:{rid}")
        h = next(h for h in self.org.handoffs.items.values() if h.source == f"post:{rid}")
        self.assertEqual((h.title, h.copy), ("Post this video on Instagram", [["Caption", "Come and fly one."]]))

    def test_what_is_refused_says_why(self):
        for data, name, why in ((b"%PDF-1.7", "a.pdf", "use a PNG"), (b"not a picture", "a.png", "can't be opened"),
                                (picture(100, 100), "a.png", "Export it at 1080"), (b"x" * 99, "a.mp4", "isn't an MP4"),
                                (video(1), "a.mp4", "between 3 seconds"),
                                (video(codec="mpeg4"), "a.mp4", "H.264")):
            self.assertIn(why, self.up(data, name, code=415)["detail"])
        self.assertEqual(list(self.s.studio.own.waiting.iterdir()), [])
        pic, clip = self.up(picture())["id"], self.up(video(), "v.mp4")["id"]
        self.assertIn("one video", self.post("/own", {"files": [pic, clip], "title": "x"}, code=409)["detail"])
        self.assertIn("name", self.post("/own", {"files": [pic], "title": " "}, code=409)["detail"])
        self.assertIn("passed", self.post("/own", {"files": [pic], "title": "x",
                                                   "post_at": "2020-01-01T10:00:00+05:30"}, code=409)["detail"])
        d = self.own(caption="")
        self.assertIn("caption", self.post(f"/drafts/{d['id']}/submit", code=409)["detail"])

    def test_arthur_never_redraws_or_learns_from_it(self):
        d = self.own()
        for verb in ("another", "options", "design"):
            self.post(f"/drafts/{d['id']}/{verb}", code=409)
        self.post(f"/drafts/{d['id']}", {"ground": "red"}, code=409)
        self.post(f"/drafts/{d['id']}/review", {"verdict": "approved"}, code=409)

    def test_a_note_goes_to_the_designer_who_sends_a_new_version(self):
        self.sign_in("meera")
        at = self.later()
        d = self.own(post_at=at.isoformat())
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.request_changes(rid, "dhruva", "make the logo bigger")
        self.assertEqual(len(self.org.desk.requests), 1)           # no model rewrites a person's post
        self.org.deliver()
        self.assertTrue([t for to, t, _ in self.tg.sent if to == "400" and "make the logo bigger" in t])
        self.assertEqual(self.see(d["id"])["stage"], "changes")
        new = self.up(picture(colour=(0, 0, 200)))["id"]
        self.post(f"/drafts/{d['id']}", {"files": [new]})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertGreater(self.board(d).getpixel((500, 500))[2], 150)
        self.assertEqual(datetime.fromisoformat(d["post_at"]), at)
        self.assertEqual(len(list((self.s.studio.own.root / d["id"]).iterdir())), 1)
        self.assertEqual(self.post(f"/drafts/{d['id']}/submit")["stage"], "waiting")

    def test_an_exact_change_to_the_caption_is_made_at_once(self):
        d = self.own(caption="Come and fly one. #kites")
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.request_changes(rid, "dhruva", "no hashtags")
        self.assertEqual(self.see(d["id"])["stage"], "waiting")
        self.assertNotIn("#", self.see(d["id"])["caption"])

    def test_changing_the_caption_while_it_is_made_does_not_lose_it(self):
        ids = [self.up(picture())["id"]]
        d = self.post("/own", {"files": ids, "title": "Kites", "caption": "a"})
        real = OwnDesigns._pictures

        def slow(me, *a):
            self.s.studio.edit(d["id"], {"caption": "b"})
            return real(me, *a)
        with mock.patch.object(OwnDesigns, "_pictures", slow):
            self.s.studio.drain()
        self.assertEqual((self.see(d["id"])["stage"], self.see(d["id"])["caption"]), ("ready", "b"))

    def test_deleting_and_tidying_leave_nothing(self):
        d = self.own()
        self.post(f"/drafts/{d['id']}/delete")
        self.assertFalse((self.s.studio.own.root / d["id"]).exists())
        self.up(picture())
        self.s.studio.own.tidy()
        self.assertEqual(len(list(self.s.studio.own.waiting.iterdir())), 2)
        with mock.patch("app.studio.own.time.time", return_value=datetime.now().timestamp() + 3 * 86400):
            self.s.studio.own.tidy()
        self.assertEqual(list(self.s.studio.own.waiting.iterdir()), [])

    def test_the_designer_role_is_small(self):
        self.assertEqual(TEMPLATES["designer"], {"posts.view", "posts.upload"})


class TestFacesInOwnDesigns(OwnBase):
    def setUp(self):
        super().setUp()
        self.s.intake.faces.found = ((400, 400, 200, 220),)

    @staticmethod
    def busy() -> bytes:
        rng = np.random.default_rng(1)
        return cv2.imencode(".png", rng.integers(0, 255, (1350, 1080, 3), np.uint8))[1].tobytes()

    def rough(self, d) -> float:
        return float(np.asarray(self.board(d).convert("L"))[500:700, 500:600].std())

    def test_hidden_until_permission_and_pulled_back_when_it_goes(self):
        d = self.own((self.busy(), "a.png"))
        self.assertEqual(d["blurred"], 1)
        hidden = self.rough(d)
        self.post(f"/own/{d['id']}/faces", {"say": "allowed"}, code=400)
        self.sign_in("meera")
        for say in ("allowed", "not_faces", "hide"):              # someone else's design
            self.post(f"/own/{d['id']}/faces", {"say": say, "confirm": True}, code=403)
        self.sign_in("dhruva")
        self.post(f"/own/{d['id']}/faces", {"say": "allowed", "confirm": True})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual(d["blurred"], 0)
        self.assertGreater(self.rough(d), hidden * 2)
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.assertEqual(len(self.org.desk.requests[rid].action.people_in_media), 1)
        self.post(f"/own/{d['id']}/faces", {"say": "hide"})
        self.assertEqual(self.org.desk.requests[rid].status.value, "blocked")
        self.s.studio.drain()
        self.assertEqual((self.see(d["id"])["stage"], self.see(d["id"])["blurred"]), ("ready", 1))

    def test_lettering_taken_for_a_face_is_the_makers_to_say_and_the_founders_to_check(self):
        self.sign_in("meera")
        d = self.own((self.busy(), "a.png"))
        self.post(f"/own/{d['id']}/faces", {"say": "allowed", "confirm": True}, code=403)
        self.post(f"/own/{d['id']}/faces", {"say": "not_faces"}, code=400)
        self.post(f"/own/{d['id']}/faces", {"say": "not_faces", "confirm": True})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((d["blurred"], d["not_faces"]), (0, "meera"))
        self.assertTrue(any("Meera said" in c["says"] for c in d["checks"]))
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.assertIn("checked for faces", self.org.desk.handle_button("dhruva", f"approve:{rid}"))

    def test_permission_is_for_these_files_only(self):
        d = self.own((self.busy(), "a.png"))
        for say in ("allowed", "not_faces"):
            self.post(f"/own/{d['id']}/faces", {"say": say, "confirm": True})
            self.s.studio.drain()
            self.assertEqual(self.see(d["id"])["blurred"], 0)
            self.post(f"/drafts/{d['id']}", {"files": [self.up(self.busy())["id"]]})
            self.s.studio.drain()
            self.assertEqual((self.see(d["id"])["blurred"], self.see(d["id"])["not_faces"]), (1, ""))

    def test_a_video_with_a_face_is_not_shown_or_sent_without_permission(self):
        self.s.intake.faces.found = ((60, 60, 60, 60),)
        d = self.own((video(), "v.mp4"))
        self.assertEqual((d["video"], len(d["boards"])), ("", 1))
        self.assertIn("A face seems to show", self.post(f"/drafts/{d['id']}/submit", code=409)["detail"])
        self.post(f"/own/{d['id']}/faces", {"say": "allowed", "confirm": True})
        self.s.studio.drain()
        self.assertTrue(self.see(d["id"])["video"])
        self.post(f"/drafts/{d['id']}/submit")


class TestSchedule(OwnBase):
    def test_everything_is_on_one_schedule_and_can_be_moved_without_asking_again(self):
        self.drop(1)
        first, second, moved = self.later(30), self.later(60), self.later(90)
        mine = self.own(post_at=second.isoformat())
        house = self.draft(headline="From Arthur", caption="Hello there.")
        self.post(f"/drafts/{house['id']}", {"post_at": first.isoformat()})
        self.assertEqual([(p["by"], p["stage"]) for p in self.get("/schedule")["posts"]],
                         [("arthur", "ready"), ("dhruva", "ready")])
        rids = [self.post(f"/drafts/{d['id']}/submit")["request"] for d in (house, mine)]
        self.org.desk.handle_button("dhruva", f"facesok:{rids[0]}")
        self.assertEqual([(p["request"], p["stage"], p["can_move"]) for p in self.get("/schedule")["posts"]],
                         [(rids[0], "planned", True), (rids[1], "waiting", True)])
        for rid in rids:
            self.assertIn("It goes out", self.post(f"/posts/{rid}/when", {"at": moved.isoformat()})["said"])
        self.org.publish_planned(second + timedelta(minutes=1))
        self.assertEqual(self.org.publisher.published, {})
        self.assertEqual(datetime.fromisoformat(self.see(mine["id"])["post_at"]), moved)
        r = self.org.desk.requests[rids[1]]
        self.assertEqual((r.status.value, caption_of(r.draft), r.draft.count("Planned for")),
                         ("pending", "Come and fly one.", 1))
        self.org.publish_planned(moved + timedelta(minutes=1))
        self.assertIn(rids[0], self.org.publisher.published)
        self.post(f"/posts/{rids[0]}/when", {"at": self.later(99).isoformat()}, code=409)

    def test_only_an_approver_moves_it_and_never_into_the_past(self):
        rid = self.post(f"/drafts/{self.own()['id']}/submit")["request"]
        self.post(f"/posts/{rid}/when", {"at": "2020-01-01T10:00:00+05:30"}, code=409)
        self.sign_in("meera")
        self.assertFalse(self.get("/schedule")["posts"][0]["can_move"])
        self.post(f"/posts/{rid}/when", {"at": self.later().isoformat()}, code=409)

    def test_an_approved_post_brought_forward_to_now(self):
        d = self.own(post_at=self.later().isoformat())
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.handle_button("dhruva", f"facesok:{rid}")
        self.assertIn("ten minutes", self.post(f"/posts/{rid}/when", {"at": ""})["said"])
        self.org.publish_planned(datetime.now(timezone.utc) + timedelta(seconds=1))
        self.assertIn(rid, self.org.publisher.published)

    def test_a_planners_post_moves_too_and_a_restart_keeps_it(self):
        from app.gate.outbound import OutboundAction
        from app.config import Settings
        from app.wiring import build_org
        rid = self.org.desk.submit(OutboundAction("post", "instagram", tier=1), "Planned for Mon 04 Jan, 18:30 "
                                   "(curiosity)\n\nWhy do kites fly?", "ai:social planner").request.id
        at = self.later()
        self.post(f"/posts/{rid}/when", {"at": at.isoformat()})
        again = build_org(Settings(), env=self.env, senders={})
        self.addCleanup(again.studio.lib.close)
        r = again.desk.requests[rid]
        self.assertEqual(datetime.fromisoformat(again.planner.schedule[rid]), at)
        self.assertEqual(caption_of(r.draft), "Why do kites fly?")
        self.assertIn("curiosity", r.draft)
        self.assertNotIn("04 Jan, 18:30", r.draft)


if __name__ == "__main__":
    unittest.main()
