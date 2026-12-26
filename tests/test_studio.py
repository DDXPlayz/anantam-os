"""The social studio end to end over its API: drop, sort, label, draft, approve, permissions. A stand-in design pack
and drawn pictures; nothing here is real and nothing is posted."""
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import COOKIE, DashboardAuth, csrf_token
from app.studio.pipeline import Pipeline, PipelineError, proxy
from app.studio.service import arrange, parse_words, short_headline
from app.wiring import build_org
from app.wiring_studio import LANE_KIND
from tests.test_e2e_loop import ENV, FakeSender
from tests.test_studio_library import NoFaces, jpeg, scene
from tools import social_pipeline

HOUSE = '''
import json, os, sys
from pathlib import Path
from PIL import Image
spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out = Path(sys.argv[2])
if "explode" in spec["headline"]:
    print(json.dumps({"ok": False, "error": "it does not fit"})); sys.exit(1)
size = {"post": (108, 135), "square": (108, 108), "reel": (108, 192)}[spec["format"]]
files = []
for i in range(1 + len(spec["slides"])):
    f = out / f"b{i}.png"
    Image.new("RGB", size, (90, 0, 0) if spec["ground"] == "red" else (30, 30, 30)).save(f)
    files.append(str(f))
Path(__file__).with_name("seen.json").write_text(json.dumps({"spec": spec, "env": sorted(os.environ)}))
layout = spec["layout"] or next(k for k in ("torn", "column", "strips", "arch") if k not in spec["avoid"])
print("a line the pack also prints")
print(json.dumps({"ok": True, "layout": layout, "files": files, "rules": [
    {"rule": "HEADLINE-BIGGEST", "board": "b0", "says": "the headline could be bigger", "hard": False}], "page": "x"}))
'''
FEEDBACK = '''
import json, sys
from pathlib import Path
with open(Path(__file__).with_name("said.txt"), "a") as f: f.write(json.dumps(sys.argv[1:]) + "\\n")
'''


def fake_pack(root: Path) -> Path:
    for rel, text in {"engine/tools/house.py": HOUSE, "pipeline/feedback.py": FEEDBACK, "VERSION": "9.9.9\n",
                      "config/brand.json": json.dumps({"name": "Someone Else", "retired_names": ["Anantam Racing"]}),
                      "feedback/FEEDBACK_LOG.md": "new\n"}.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return root


class Base(unittest.TestCase):
    pack = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=str(self.dir / "a.db"))
        if self.pack:
            fake_pack(self.dir / "social-pipeline")
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        self.s = self.org.studio
        self.s.intake.faces = NoFaces()
        self.addCleanup(self.s.lib.close)
        self.state = AppState(Secrets("tg", "wa", "app"), self.org.dispatcher, outbox=self.org.outbox,
                              auth=DashboardAuth("dash-secret"), org=self.org)
        self.c = TestClient(create_app(self.state), base_url="https://testserver")
        self.sign_in("dhruva")

    def sign_in(self, person):
        cookie = self.state.auth.make_session(person)
        self.c.cookies.set(COOKIE, cookie)
        self.h = {"X-CSRF": csrf_token(self.state.auth, cookie)}

    def post(self, url, body=None, code=200):
        r = self.c.post("/api/v1/studio" + url, json=body or {}, headers=self.h)
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def get(self, url, code=200):
        r = self.c.get("/api/v1/studio" + url)
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def drop(self, n=4, event="Robotics Day", start=0, day="2026:11:22"):
        batch = self.post("/batches", {"event_name": event})["id"]
        for i in range(n):
            data = jpeg(scene(start + i), f"{day} 1{i % 10}:00:00")
            r = self.c.put("/api/v1/studio/upload", params={"batch": batch, "name": f"IMG_{start + i}.jpg"},
                           content=data, headers=self.h)
            self.assertEqual(r.status_code, 200, r.text)
        self.s.intake.drain()
        return self.get("/photos?sort=oldest")["photos"]

    def draft(self, **body):
        d = self.post("/drafts", {"brief": "Our robotics day", **body})
        self.s.studio.drain()
        return self.see(d["id"])

    def see(self, did):
        return next(d for d in self.get("/drafts")["drafts"] if d["id"] == did)

    def with_face(self, event="Robotics Day"):
        """One photo with one face on it, in its own event."""
        self.s.intake.faces.found = ((300, 200, 200, 220),)
        self.drop(1, event, start=70)
        self.s.intake.faces.found = ()
        return self.get("/photos?text=" + event.split()[0])["photos"][0]


class TestDropping(Base):
    def test_a_drop_is_sorted_labelled_and_searchable(self):
        photos = self.drop(3)
        self.assertEqual({p["event_name"] for p in photos}, {"Robotics Day"})
        self.assertTrue(all(p["taken"].startswith("2026-11-22") and 0 < p["score"] <= 100 for p in photos))
        o = self.get("/overview")
        self.assertEqual(o["progress"]["counts"]["kept"], 3)
        self.assertEqual(o["pipeline"]["version"], "9.9.9")
        thumb = self.c.get(f"/api/v1/studio/photos/{photos[0]['id']}/thumb")
        self.assertEqual(thumb.headers["content-type"], "image/jpeg")
        self.assertEqual(self.get("/photos?text=robotics")["total"], 3)
        self.assertEqual(self.get("/photos?text=chess")["total"], 0)

    def test_zip_and_what_is_refused(self):
        batch = self.post("/batches", {"event_name": "Zip"})["id"]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../../evil.jpg", jpeg(scene(1)))
            z.writestr("notes.txt", "hello")
        put = lambda name, data, **q: self.c.put(  # noqa: E731
            "/api/v1/studio/upload", params={"batch": batch, "name": name, **q}, content=data, headers=self.h)
        got = put("all.zip", buf.getvalue()).json()
        self.assertEqual((got["waiting"], got["skipped"]), (1, 1))
        self.assertFalse(list(self.dir.glob("evil.jpg")))
        self.assertEqual(put("run.exe", b"x").status_code, 415)
        self.assertEqual(put("a.jpg", b"").status_code, 415)
        self.assertEqual(put("a.jpg", b"x", batch="nope").status_code, 404)
        self.assertEqual(self.c.put("/api/v1/studio/upload", params={"batch": batch, "name": "a.jpg"}, content=b"x"
                                    ).status_code, 403)
        self.assertEqual(len(list((self.s.lib.inner / "waiting").iterdir())), 1)

    def test_labels_in_bulk(self):
        ids = [p["id"] for p in self.drop(3)]
        self.post("/photos/edit", {"ids": ids, "add_tags": ["soldering", "<b>"], "favourite": True})
        self.post("/photos/edit", {"ids": ids[:1], "people": ["Test Person"], "day": "2026-11-23"})
        p = self.get(f"/photos/{ids[0]}")
        self.assertEqual((p["tags"], p["people"], p["favourite"]), (["soldering", "b"], ["Test Person"], True))
        self.assertTrue(p["taken"].startswith("2026-11-23") and p["taken_from"] == "you")
        self.assertEqual(self.get("/photos?who_in=Test%20Person")["total"], 1)
        self.post("/photos/edit", {"ids": ids, "score": 100}, code=400)
        self.post("/photos/edit", {"ids": ["../x"]}, code=400)

    def test_set_aside_bring_back_and_delete_for_good(self):
        ids = [p["id"] for p in self.drop(2)]
        self.post("/photos/discard", {"ids": ids[:1]})
        self.assertEqual(self.get("/photos?status=discarded")["total"], 1)
        self.post("/photos/restore", {"ids": ids[:1]})
        self.assertEqual(self.get("/photos")["total"], 2)
        self.post("/photos/erase", {"ids": ids[:1]}, code=400)
        self.post("/photos/erase", {"ids": ids[:1], "confirm": True})
        self.assertEqual(self.get("/photos?status=")["total"], 1)
        self.get(f"/photos/{ids[0]}", code=404)

    def test_events_can_be_renamed_and_merged(self):
        self.drop(1, "Workshop", start=20)
        self.drop(1, "Workshpo", start=30)
        by = {e["name"]: e["id"] for e in self.get("/events")["events"]}
        self.post(f"/events/{by['Workshpo']}/merge", {"into": by["Workshop"]})
        self.post(f"/events/{by['Workshop']}", {"name": "Winter Workshop", "day": "2026-11-21"})
        [e] = self.get("/events")["events"]
        self.assertEqual((e["name"], e["day"], e["photos"]), ("Winter Workshop", "2026-11-21", 2))
        self.assertTrue(list(self.s.lib.root.glob("library/2026/2026-11-21 Winter Workshop/*.jpg")))
        self.post(f"/events/{by['Workshop']}", {"day": "yesterday"}, code=409)

    def test_who_may_do_what(self):
        ids = [p["id"] for p in self.drop(1)]
        self.sign_in("ravi")                                      # a volunteer sees posts, never the children's photos
        self.get("/photos", code=403)
        self.assertEqual(self.c.get(f"/api/v1/studio/photos/{ids[0]}/work").status_code, 403)
        self.assertIsNone(self.get("/overview")["progress"])
        self.assertEqual(self.get("/drafts")["drafts"], [])
        self.post("/drafts", {"brief": "x"}, code=403)
        self.sign_in("asha")                                      # the social lead works with photos, not permissions
        self.assertEqual(self.get("/photos")["total"], 1)
        self.post("/photos/edit", {"ids": ids, "people": ["X"]}, code=403)
        self.post("/photos/erase", {"ids": ids, "confirm": True}, code=403)
        self.post("/faces", {"photo": ids[0], "allow": True, "scopes": ["social"], "confirm": True}, code=403)
        self.post(f"/photos/{ids[0]}/blur", {"clear": True}, code=403)
        self.c.cookies.clear()
        self.get("/overview", code=401)

    def test_pictures_cannot_be_read_from_outside_their_folder(self):
        for path in ("..%2F..%2Fa.db", "../library.db", "%2Fetc%2Fpasswd"):
            self.assertEqual(self.c.get(f"/api/v1/studio/boards/{path}").status_code, 404)

    def test_people_need_the_face_model(self):
        self.post("/people/switch", {"on": True}, code=409)
        self.assertEqual(self.get("/people")["groups"], [])

    def test_a_finished_drop_tells_whoever_dropped_it(self):
        self.drop(5)
        self.state.run_sync(lambda: None)                       # the message goes out on the organisation's thread
        self.assertIn("Your 5 photos are sorted", self.tg.sent[-1][1])


class TestScreens(Base):
    def test_both_pages_load_the_studio_and_only_signed_in_people_get_it(self):
        for page in ("/api/v1/ui", "/api/v1/mobile/"):
            self.assertIn("/api/v1/ui/social-studio.js", self.c.get(page).text)
        js = self.c.get("/api/v1/ui/social-studio.js")
        self.assertEqual(js.status_code, 200)
        self.assertNotRegex(js.text, r"https?://")                 # nothing is fetched from outside
        self.c.cookies.clear()
        self.assertEqual(self.c.get("/api/v1/ui/social-studio.js").status_code, 401)


class TestDrafts(Base):
    def test_one_picture_from_brief_to_desk_to_job(self):
        self.drop(4)
        d = self.draft(brief="Make a post about our robotics day")
        self.assertEqual((d["stage"], d["headline"], len(d["photos"]), len(d["boards"])),
                         ("ready", "Our robotics day", 3, 1))
        self.assertEqual(self.c.get("/api/v1/studio/boards/" + d["boards"][0]).headers["content-type"], "image/jpeg")
        said = self.post(f"/drafts/{d['id']}/submit")
        self.assertIn("Nothing is posted", said["said"])
        self.assertEqual((said["stage"], said["can_edit"], said["can_approve"]), ("waiting", False, True))
        self.post(f"/drafts/{d['id']}", {"headline": "Changed"}, code=409)
        self.post(f"/drafts/{d['id']}/submit", code=409)
        r = self.org.desk.requests[said["request"]]
        self.assertEqual((r.action.tier, r.action.people_in_media, len(r.media)), (2, [], 1))
        self.assertIn("checked for faces", self.org.desk.handle_button("dhruva", f"approve:{r.id}"))
        self.org.desk.handle_button("dhruva", f"facesok:{r.id}")         # the approver looked at the board (ADR-0026)
        self.assertEqual(self.see(d["id"])["stage"], "to post")           # no account connected: a person posts it
        self.assertEqual({p["used"] for p in self.get("/photos")["photos"]}, {0, 1})
        said = (self.dir / "social-pipeline" / "pipeline" / "said.txt").read_text()
        self.assertIn('"approved"', said)

    def test_photo_dump_uses_every_photo_once_and_never_more_than_ten_pages(self):
        for n in range(2, 25):
            ids = [str(i) for i in range(n)]
            pages = arrange(ids)
            inside = [p for s in pages for p in s["photos"]]
            self.assertLessEqual(len(pages) + 1, 10)
            self.assertEqual(ids[n - len(inside):], inside)
            self.assertTrue(all(1 <= len(s["photos"]) <= 3 for s in pages))
        self.drop(6)
        d = self.draft(kind="dump")
        self.assertEqual(len(d["boards"]), len(d["slides"]) + 1)
        s = self.post(f"/drafts/{d['id']}/submit")
        self.assertTrue(self.org.desk.requests[s["request"]].draft.startswith("Photo dump:"))

    def test_reel_is_a_video(self):
        self.drop(3)
        d = self.draft(kind="reel")
        self.assertTrue(d["video"].endswith(".mp4"), d["problem"])
        self.assertEqual(self.c.get("/api/v1/studio/boards/" + d["video"]).headers["content-type"], "video/mp4")
        s = self.post(f"/drafts/{d['id']}/submit")
        [m] = self.org.desk.requests[s["request"]].media
        self.assertEqual(self.org.media.assets[m].kind, "video")
        self.assertEqual(self.c.get(f"/dashboard/media/{m}").headers["content-type"], "video/mp4")   # approval page

    def test_a_persons_words_win_and_the_old_name_never_appears(self):
        self.drop(1)
        d = self.draft(headline="Team Anantam Racing builds", brief="anantam-racing robotics day")
        self.assertEqual(d["headline"], "Team Anantam builds")
        self.assertNotIn("racing", json.dumps(d).lower())
        brand = json.loads((self.dir / "social-pipeline/config/brand.json").read_text())
        self.assertEqual(brand["name"], Settings().org_name)
        d = self.post(f"/drafts/{d['id']}", {"caption": "Written by me", "slug": "Anantam Racing HQ"})
        self.assertEqual((d["caption"], d["slug"]), ("Written by me", "Anantam HQ"))
        ok = self.s.studio.better_words(d["id"], json.dumps({"headline": "New", "caption": "New"}), "Claude")
        self.assertTrue(ok)
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((d["headline"], d["caption"]), ("Team Anantam builds", "Written by me"))

    def test_editing_only_the_caption_does_not_draw_again(self):
        self.drop(1)
        d = self.draft()
        self.assertEqual(self.post(f"/drafts/{d['id']}", {"caption": "Hello"})["status"], "ready")
        self.assertEqual(self.post(f"/drafts/{d['id']}", {"ground": "red"})["status"], "making")
        self.s.studio.drain()
        self.assertEqual(self.see(d["id"])["ground"], "red")
        self.post(f"/drafts/{d['id']}", {"boards": []}, code=409)

    def test_designs_do_not_repeat_and_grounds_alternate(self):
        self.drop(2)
        a, b, c = self.draft(), self.draft(), self.draft()
        self.assertEqual(len({x["made_with"] for x in (a, b, c)}), 3)
        self.assertEqual([x["ground"] for x in (a, b, c)], ["dark", "red", "dark"])
        self.post(f"/drafts/{c['id']}/another")
        self.s.studio.drain()
        self.assertNotEqual(self.see(c["id"])["made_with"], c["made_with"])

    def test_a_number_nobody_confirmed_is_pointed_out_and_not_taken_from_a_model(self):
        self.drop(1)
        self.s.studio.ask = lambda s, u: (json.dumps({"headline": "4000 students came", "caption": "Wow"}),
                                          "a free model")
        d = self.draft()
        self.assertNotIn("4000", d["headline"])
        d = self.post(f"/drafts/{d['id']}", {"caption": "4000 students came"})
        self.assertTrue([c for c in d["checks"] if "number" in c["says"]])
        self.assertFalse([c for c in self.draft(brief="4000 students came")["checks"] if "number" in c["says"]])

    def test_claude_improves_the_quick_words_when_the_lane_is_on(self):
        self.drop(1)
        self.org.social.lane = self.org.lane
        d = self.draft()
        [job] = [j for j in self.org.lane.queued() if j.kind == LANE_KIND]
        self.assertNotIn("Test", job.context)
        job = self.org.lane.claim_next(lambda j: j.kind == LANE_KIND)
        self.org.lane.complete(job.id, 'Here: {"headline": "They built it", '
                                   '"second": "", "detail": "", "caption": "Good day."}')
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((d["headline"], d["caption"], d["written_by"]), ("They built it", "Good day.", "Claude"))

    def test_planned_time_waits_and_survives_a_rewrite(self):
        self.drop(1)
        d = self.draft()
        self.post(f"/drafts/{d['id']}", {"post_at": "2020-01-01T10:00:00+05:30"}, code=409)
        at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        self.post(f"/drafts/{d['id']}", {"post_at": at})
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.request_changes(rid, "dhruva")
        self.org.desk.handle_note("dhruva", "shorter")
        self.org.router = None
        r = self.org.desk.requests[rid]
        self.assertEqual(r.status.value, "changes_requested")
        self.assertEqual(self.see(d["id"])["stage"], "changes")
        self.post(f"/drafts/{d['id']}", {"caption": "Shorter."})
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.handle_button("dhruva", f"facesok:{rid}")
        self.assertEqual(self.see(d["id"])["stage"], "planned")
        self.assertNotIn(rid, self.org.publisher.published)

    def test_a_note_changes_the_words_on_the_card_and_in_the_studio(self):
        self.drop(1)
        d = self.draft()
        at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        self.post(f"/drafts/{d['id']}", {"post_at": at})
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.request_changes(rid, "dhruva", "shorter")
        now, new = self.see(d["id"]), next(r for r in self.org.desk.pending() if r.replaces == rid)
        self.assertEqual(now["stage"], "waiting")
        self.assertLess(len(now["caption"]), len(d["caption"]))
        self.assertTrue(new.draft.endswith(now["caption"]))
        self.assertEqual(self.org.planner.schedule[new.id], at)

    def test_take_back_and_delete(self):
        self.drop(1)
        d = self.draft()
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        d = self.post(f"/drafts/{d['id']}/back")
        self.assertEqual((d["stage"], self.org.desk.requests[rid].status.value), ("ready", "rejected"))
        self.post(f"/drafts/{d['id']}/delete")
        self.assertEqual(self.get("/drafts")["drafts"], [])

    def test_what_goes_wrong_is_said_plainly(self):
        self.assertIn("at least two", self.post("/drafts", {"brief": "x", "kind": "dump"}, code=409)["detail"])
        self.assertIn("about", self.post("/drafts", {}, code=409)["detail"])
        d = self.draft(headline="explode")
        self.assertEqual((d["stage"], d["problem"]), ("failed", "it does not fit"))
        self.post(f"/drafts/{d['id']}/submit", code=409)
        self.post(f"/drafts/{d['id']}", {"headline": "Fine now"})
        self.s.studio.drain()
        self.assertEqual(self.see(d["id"])["stage"], "ready")

    def test_no_photos_is_fine_for_an_announcement(self):
        d = self.draft(brief="Applications are open")
        self.assertEqual((d["stage"], d["photos"]), ("ready", []))


class TestFaces(Base):
    def test_hidden_until_permission_then_shown_then_pulled_back(self):
        p = self.with_face()
        self.assertEqual((p["faces"], p["face_state"]), (1, "hidden"))
        d = self.draft(photos=[p["id"]])
        self.assertEqual(d["blurred"], 1)
        seen = lambda: json.loads((self.dir / "social-pipeline/engine/tools/seen.json").read_text())  # noqa: E731
        self.assertIn("safe", Path(seen()["spec"]["photos"][0]["src"]).parts)
        ev = p["event"]
        self.post("/faces", {"event": ev, "allow": True, "scopes": ["social"]}, code=400)          # needs confirming
        self.post("/faces", {"event": ev, "allow": True, "scopes": ["social"], "confirm": True})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual(d["blurred"], 0)
        self.assertIn("work", Path(seen()["spec"]["photos"][0]["src"]).parts)
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        r = self.org.desk.requests[rid]
        self.assertEqual((r.action.people_in_media, r.action.tier), ([f"class:event-{ev}"], 3))
        self.assertEqual(self.post("/faces", {"event": ev, "allow": False})["pulled_back"], 1)
        self.assertEqual(r.status.value, "blocked")
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((d["stage"], d["blurred"]), ("ready", 1))
        self.assertFalse([a for a in self.org.media.assets.values() if a.id in r.media])

    def test_permission_survives_a_restart(self):
        p = self.with_face()
        self.post("/faces", {"photo": p["id"], "allow": True, "scopes": ["social"], "confirm": True})
        self.org.save_state()
        org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        self.addCleanup(org.studio.lib.close)
        self.assertEqual(org.studio.faces_of(org.studio.lib.photo(p["id"])), "allowed")

    def test_erasing_a_photo_removes_every_unposted_picture_of_it(self):
        ids = [p["id"] for p in self.drop(3)]
        d = self.draft(photos=ids)
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        old = self.s.studio.boards / d["boards"][0]
        self.assertEqual(self.post("/photos/erase", {"ids": ids[:1], "confirm": True})["pulled_back"], 1)
        self.assertFalse(old.exists())
        self.assertEqual(self.org.desk.requests[rid].status.value, "blocked")
        self.s.studio.drain()
        self.assertEqual(self.see(d["id"])["photos"], ids[1:])

    def test_a_face_the_finder_missed(self):
        [p] = self.drop(1)
        d = self.draft(photos=[p["id"]])
        got = self.post(f"/photos/{p['id']}/blur", {"box": [0.4, 0.3, 0.2, 0.2]})
        self.assertEqual(got["faces"], 1)
        self.assertEqual(self.c.get(f"/api/v1/studio/photos/{p['id']}/safe").status_code, 200)
        self.s.studio.drain()
        self.assertEqual(self.see(d["id"])["blurred"], 1)
        self.post(f"/photos/{p['id']}/blur", {"box": [0.4, "x"]}, code=409)
        self.assertEqual(self.post(f"/photos/{p['id']}/blur", {"clear": True})["faces"], 0)


class TestWithoutThePack(Base):
    pack = False

    def test_plain_pictures_still_work(self):
        self.drop(3)
        d = self.draft(kind="dump")
        self.assertEqual((d["stage"], d["made_with"], len(d["boards"])), ("ready", "plain", 3))
        self.assertTrue([c for c in d["checks"] if "isn't installed" in c["says"]])
        self.assertFalse(self.get("/overview")["pipeline"]["installed"])
        self.post(f"/drafts/{d['id']}/design", code=409)


class TestPipelineBridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_no_secret_reaches_the_pack(self):
        p = Pipeline(fake_pack(self.dir / "pack"), name="Anantam", about="x")
        spec = {"name": "t", "headline": "Hi", "format": "post", "ground": "dark", "slides": [], "photos": [],
                "layout": "", "avoid": []}
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "k", "TELEGRAM_BOT_TOKEN": "t", "DASHBOARD_SECRET": "s"}):
            p.house(spec, self.dir / "out")
        env = json.loads((self.dir / "pack/engine/tools/seen.json").read_text())["env"]
        self.assertFalse({"GROQ_API_KEY", "TELEGRAM_BOT_TOKEN", "DASHBOARD_SECRET"} & set(env))

    def test_a_paid_key_stops_the_designer(self):
        p = Pipeline(fake_pack(self.dir / "pack"), name="Anantam", about="x")
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "not-a-real-key"}):
            self.assertIn("paid API", p.designer_problem())
            with self.assertRaises(PipelineError):
                p.design(run_id="a", brief="x", fmt="post", photos=[], outdir=self.dir)

    def test_the_designer_sees_only_stand_ins_and_the_real_photo_goes_in_after(self):
        root = fake_pack(self.dir / "pack")
        (root / "ai").mkdir()
        (root / "ai/run.py").write_text('''
import json, sys
from pathlib import Path
from PIL import Image
rid = sys.argv[sys.argv.index("--run-id") + 1]
slot = Path("engine/assets/photos/run/P1.jpg")
seen = Image.open(slot).convert("L").resize((40, 40))
Path("runs", rid, "run.json").write_text(json.dumps({"page": "posts/x.html", "approved": True, "cost_usd": 0.1,
    "final_critique": {"score": 7, "one_line": "good"}, "detail": seen.getextrema()}))
Path("engine/posts").mkdir(exist_ok=True)
Path("engine/posts/x.html").write_text("page")
''')
        (root / "engine/tools/render.py").write_text('''
import shutil, sys
from pathlib import Path
Path("out").mkdir(exist_ok=True)
shutil.copy("assets/photos/run/P1.jpg", f"out/{sys.argv[5]}.png")
''')
        src = self.dir / "real.jpg"
        src.write_bytes(jpeg(scene(3)))
        p = Pipeline(root, name="Anantam", about="x")
        with mock.patch.object(p, "designer_problem", return_value=None):
            got = p.design(run_id="d1-1", brief="x", fmt="post", photos=[{"src": src, "w": 1200, "h": 900}],
                           outdir=self.dir / "out")
        self.assertEqual((got["approved"], got["score"]), (True, 7))
        self.assertEqual(got["files"][0].read_bytes(), src.read_bytes())
        self.assertFalse((root / "engine/assets/photos/run").exists())

    def test_a_stand_in_shows_nothing(self):
        src, dst = self.dir / "a.jpg", self.dir / "b.jpg"
        src.write_bytes(jpeg(scene(4)))
        proxy(src, dst)
        img = Image.open(dst).convert("L")
        self.assertEqual(img.size, (1200, 900))
        rows = list(img.crop((400, 400, 440, 401)).getdata())
        self.assertLess(max(abs(a - b) for a, b in zip(rows, rows[1:], strict=False)), 6)

    def test_install_keeps_what_was_learned_and_refuses_bad_zips(self):
        fake_pack(self.dir / "src/anantam-social-pipeline")
        z = self.dir / "p.zip"
        with zipfile.ZipFile(z, "w") as f:
            for p in (self.dir / "src").rglob("*"):
                f.write(p, p.relative_to(self.dir / "src").as_posix())
        target = self.dir / "data/social-pipeline"
        self.assertEqual(social_pipeline.install(z, target), "9.9.9")
        (target / "feedback/FEEDBACK_LOG.md").write_text("what Dhruva said")
        social_pipeline.install(z, target)
        self.assertEqual((target / "feedback/FEEDBACK_LOG.md").read_text(), "what Dhruva said")
        bad = self.dir / "bad.zip"
        for name in ("x/engine/other.py", "../up.py"):
            with zipfile.ZipFile(bad, "w") as f:
                f.writestr("x/engine/tools/house.py" if name.startswith("..") else "readme", "x")
                f.writestr(name, "x")
            with self.assertRaises(ValueError):
                social_pipeline.install(bad, target)
        self.assertTrue((target / "VERSION").exists())

    def test_a_plain_headline_ends_where_a_person_would(self):
        for topic, want in {"Workshop open to school teams, first Saturday": "Workshop open to school teams",
                            "We are taking our new cars to the science fair in Delhi": "We are taking our new cars",
                            "Diwali": "Diwali"}.items():
            self.assertEqual(short_headline(topic), want)

    def test_words_are_read_from_messy_answers(self):
        self.assertIsNone(parse_words("sorry"))
        self.assertIsNone(parse_words('{"headline": "x"}'))
        self.assertEqual(parse_words('```json\n{"headline": "A", "caption": "B\nC"}\n```')["caption"], "B\nC")


if __name__ == "__main__":
    unittest.main()
