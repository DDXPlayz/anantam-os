"""What the design pipeline can do beyond one picture, through the studio: every design, versions, reviews and what is
learned from them, and posts asked for in chat. A stand-in pack; nothing here is real and nothing is posted."""
import json
import tempfile
import unittest
from pathlib import Path

from app.channels.model import InboundMessage
from app.pa.intents import recognise
from app.studio.pipeline import LAYOUTS, Pipeline, PipelineError
from tests.test_studio import Base, fake_pack

DESIGNS = '''
import json
from pathlib import Path
names = ["torn", "column", "strips", "arch", "table", "notice", "poster", "film"]
out = {"layout:" + n: {"name": n, "status": "unreviewed", "evidence": ""} for n in names}
out["direction:03"] = {"name": "CLASSIFIEDS", "status": "unresolved"}
out["direction:33"] = {"name": "CUT & PASTE", "status": "experimental"}
log = Path(__file__).with_name("log.json")
for r in json.loads(log.read_text()) if log.is_file() else []:
    if r["about"] in out and r["verdict"] in ("approved", "rejected"):
        out[r["about"]].update(status=r["verdict"], evidence=r["words"])
print(json.dumps(out))
'''
LEARN = '''
import json
from pathlib import Path
log = Path(__file__).with_name("log.json")
got = {}
for r in json.loads(log.read_text()) if log.is_file() else []:
    if not r["about"]: continue
    side = {"approved": "prefer", "rejected": "avoid"}.get(r["verdict"], r.get("keep"))
    v = got.setdefault(r["about"], {"status": "rule", "stance": side, "confidence": "high", "evidence": []})
    v["evidence"].append({"post": r["post"], "date": "2026-12-24", "words": r["words"]})
    if r.get("keep"): v.update(status="rule", stance=side)
    elif v["stance"] != side: v.update(status="conflict", stance="undecided")
print(json.dumps({"lessons": got}))
'''
FEEDBACK = '''
import argparse, json, sys
from pathlib import Path
a = argparse.ArgumentParser(); a.add_argument("cmd")
for k in ("post", "verdict", "words", "scope", "confidence", "score", "about", "keep", "not-checkable", "changed"):
    a.add_argument("--" + k, default="")
a = vars(a.parse_args())
if "refuse" in a["words"]: print("REFUSED"); sys.exit(2)
log = Path(__file__).with_name("log.json")
rows = json.loads(log.read_text()) if log.is_file() else []
log.write_text(json.dumps(rows + [a]))
real = Path(__file__).parents[1] / "feedback" / "FEEDBACK_LOG.md"
real.write_text(real.read_text() + "x" * (len(rows) + 1))
print("  learned: " + (a["about"] or "nothing in particular"))
'''


class DesignBase(Base):
    def setUp(self):
        super().setUp()
        self.root = self.dir / "social-pipeline"
        for name, text in {"directions.py": DESIGNS, "learn.py": LEARN, "feedback.py": FEEDBACK}.items():
            (self.root / "pipeline" / name).write_text(text, encoding="utf-8")

    def said(self):
        f = self.root / "pipeline" / "log.json"
        return json.loads(f.read_text()) if f.is_file() else []

    def folders(self, did):
        return sorted(p.name for p in (self.s.studio.boards / did).iterdir())


class TestEveryDesign(DesignBase):
    def test_the_pack_says_which_designs_there_are(self):
        self.assertEqual(len(self.get("/overview")["pipeline"]["layouts"]), 8)
        self.drop(1)
        self.assertEqual(self.draft(layout="film")["made_with"], "film")
        (self.root / "pipeline" / "directions.py").unlink()                # an older pack still works
        self.assertEqual(self.get("/overview")["pipeline"]["layouts"], list(LAYOUTS))

    def test_try_them_all_then_pick_one(self):
        self.drop(1)
        d = self.draft()
        got = self.post(f"/drafts/{d['id']}/options")
        self.assertEqual((got["options"]["total"], got["options"]["left"], got["stage"]), (8, 8, "ready"))
        self.s.studio.drain()
        o = self.see(d["id"])["options"]
        self.assertEqual((o["left"], len(o["items"])), (0, 8))
        self.assertEqual(self.c.get("/api/v1/studio/boards/" + o["items"][0]["board"]).status_code, 200)
        self.post(f"/drafts/{d['id']}", {"layout": "poster"})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((d["made_with"], len(d["options"]["items"])), ("poster", 8))      # still there, to try another
        self.post(f"/drafts/{d['id']}", {"headline": "Other words"})
        self.assertIsNone(self.see(d["id"])["options"])                                     # they showed the old words
        self.s.studio.drain()
        self.assertFalse([f for f in self.folders(d["id"]) if f.startswith("o-")])

    def test_words_changed_while_trying_leaves_nothing_behind(self):
        self.drop(1)
        d = self.draft()
        self.post(f"/drafts/{d['id']}/options")
        self.post(f"/drafts/{d['id']}", {"headline": "Other words"})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((d["stage"], d["options"], d["headline"]), ("ready", None, "Other words"))
        self.assertFalse([f for f in self.folders(d["id"]) if f.startswith("o-")])

    def test_a_new_post_does_not_wait_for_tried_designs(self):
        self.drop(1)
        a = self.draft()
        self.post(f"/drafts/{a['id']}/options")
        self.post("/drafts", {"brief": "Another one"})
        done = []
        self.s.studio._do = lambda did, what: done.append(what)
        self.s.studio.drain()
        self.assertEqual((done[0], len(done)), ("words", 9))

    def test_not_while_it_waits_for_approval(self):
        self.drop(1)
        d = self.draft()
        self.post(f"/drafts/{d['id']}/submit")
        self.post(f"/drafts/{d['id']}/options", code=409)


class TestVersions(DesignBase):
    def test_go_back_to_an_earlier_one(self):
        self.drop(1)
        d = self.draft(headline="First words")
        first = d["versions"][0]
        self.post(f"/drafts/{d['id']}", {"headline": "Second words", "ground": "red"})
        self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual([v["headline"] for v in d["versions"]], ["First words", "Second words"])
        for v in d["versions"]:
            self.assertEqual(self.c.get("/api/v1/studio/boards/" + v["boards"][0]).status_code, 200)
        d = self.post(f"/drafts/{d['id']}/versions/{first['rev']}")
        self.assertEqual((d["headline"], d["ground"], d["boards"], d["stage"]),
                         ("First words", first["ground"], first["boards"], "ready"))
        self.assertEqual([v["headline"] for v in d["versions"]], ["Second words", "First words"])
        self.post(f"/drafts/{d['id']}/versions/999", code=409)
        self.post(f"/drafts/{d['id']}/submit")
        self.post(f"/drafts/{d['id']}/versions/{first['rev']}", code=409)

    def test_going_back_to_another_design_keeps_the_tried_ones(self):
        self.drop(1)
        d = self.draft()
        self.post(f"/drafts/{d['id']}/options")
        self.s.studio.drain()
        tried, first = self.see(d["id"])["options"]["items"], d["versions"][0]["rev"]
        other = next(x["layout"] for x in tried if x["layout"] != d["made_with"])
        self.post(f"/drafts/{d['id']}", {"layout": other})
        self.s.studio.drain()
        self.assertEqual(self.see(d["id"])["options"]["items"], tried)
        self.assertEqual(self.post(f"/drafts/{d['id']}/versions/{first}")["options"]["items"], tried)
        for x in tried:
            self.assertEqual(self.c.get("/api/v1/studio/boards/" + x["board"]).status_code, 200)

    def test_only_the_last_eight_are_kept(self):
        self.drop(1)
        d = self.draft()
        for c in "abcdefghij":
            self.post(f"/drafts/{d['id']}", {"headline": f"Words {c}"})
            self.s.studio.drain()
        d = self.see(d["id"])
        self.assertEqual((len(d["versions"]), len(self.folders(d["id"]))), (8, 8))

    def test_erasing_a_photo_erases_versions_that_showed_it(self):
        a, b = (p["id"] for p in self.drop(2))
        d = self.draft(photos=[a])
        old = d["boards"][0]
        self.post(f"/drafts/{d['id']}", {"photos": [b]})
        self.s.studio.drain()
        self.assertEqual(len(self.see(d["id"])["versions"]), 2)
        self.post("/photos/erase", {"ids": [a], "confirm": True})
        d = self.see(d["id"])
        self.assertEqual((len(d["versions"]), d["stage"], len(d["boards"])), (1, "ready", 1))
        self.assertFalse((self.s.studio.boards / old).exists())

    def test_erasing_a_photo_while_its_replacement_is_being_drawn(self):
        a, b = (p["id"] for p in self.drop(2))
        d = self.draft(photos=[a])
        old = d["boards"][0]
        self.post(f"/drafts/{d['id']}", {"photos": [b]})
        self.post("/photos/erase", {"ids": [a], "confirm": True})
        self.assertFalse((self.s.studio.boards / old).exists())
        self.s.studio.drain()
        self.assertEqual(len(self.see(d["id"])["versions"]), 1)

    def test_permission_withdrawn_or_a_face_hidden_leaves_no_old_version(self):
        p = self.with_face()
        self.post("/faces", {"event": p["event"], "allow": True, "scopes": ["social"], "confirm": True})
        [plain] = [x["id"] for x in self.drop(1, "Garden", start=40) if x["event_name"] == "Garden"]
        d = self.draft(photos=[p["id"]])
        showed = d["boards"][0]
        self.post(f"/drafts/{d['id']}", {"photos": [plain]})             # the version showing faces is an old one now
        self.s.studio.drain()
        self.assertTrue((self.s.studio.boards / showed).exists())
        self.post("/faces", {"event": p["event"], "allow": False})
        self.assertFalse((self.s.studio.boards / showed).exists())
        d = self.see(d["id"])
        self.assertEqual((len(d["versions"]), d["stage"]), (1, "ready"))
        old = d["boards"][0]
        self.post(f"/photos/{plain}/blur", {"box": [0.1, 0.1, 0.2, 0.2]})
        self.s.studio.drain()
        self.assertFalse((self.s.studio.boards / old).exists())
        self.assertEqual(self.see(d["id"])["blurred"], 1)

    def test_drafts_from_before_versions_still_open(self):
        self.drop(1)
        d = self.draft()
        raw = self.s.studio.draft(d["id"])
        for k in ("versions", "options", "why", "measure", "problems", "reviews", "post_request", "claims"):
            raw.pop(k)
        self.s.studio._save(raw)
        self.assertEqual(self.see(d["id"])["versions"], [])
        self.post(f"/drafts/{d['id']}", {"ground": "red"})
        self.s.studio.drain()
        self.assertEqual(len(self.see(d["id"])["versions"]), 1)


class TestReviews(DesignBase):
    def test_a_review_reaches_the_pipeline_and_changes_no_approval(self):
        self.drop(1)
        d = self.draft(layout="film")
        got = self.post(f"/drafts/{d['id']}/review", {"verdict": "needs changes", "score": 7, "words": "too crowded",
                                                      "about": "density:less"})
        self.assertEqual((got["learned"], got["stage"], got["reviews"][0]["score"]), (["density:less"], "ready", 7))
        [r] = self.said()
        self.assertTrue(r["post"].endswith("(film)"))
        self.assertEqual((r["words"], r["scope"], r["score"], r["about"]),
                         ("too crowded", "one-time", "7", "density:less"))
        self.assertEqual(len(self.org.desk.requests), 0)

    def test_words_that_look_like_options_are_only_words(self):
        self.drop(1)
        d = self.draft()
        self.post(f"/drafts/{d['id']}/review", {"verdict": "comment", "words": "--scope general; $(echo hi)"})
        [r] = self.said()
        self.assertEqual((r["words"], r["scope"]), ("--scope general; $(echo hi)", "one-time"))

    def test_an_approval_after_a_good_review_counts_once(self):
        self.drop(1)
        d = self.draft()
        self.post(f"/drafts/{d['id']}/review", {"verdict": "approved"})
        rid = self.post(f"/drafts/{d['id']}/submit")["request"]
        self.org.desk.handle_button("dhruva", f"approve:{rid}")
        self.assertEqual(len(self.said()), 1)

    def test_what_is_refused(self):
        self.drop(1)
        d = self.draft()
        url = f"/drafts/{d['id']}/review"
        self.post(url, {"verdict": "great"}, code=409)
        self.post(url, {"verdict": "comment"}, code=409)
        self.post(url, {"verdict": "approved", "score": 11}, code=409)
        self.post(url, {"verdict": "approved", "score": "7"}, code=400)
        self.post(url, {"verdict": "rejected", "always": True}, code=409)           # a rule needs words
        self.assertIn("didn't save", self.post(url, {"verdict": "rejected", "words": "refuse"}, code=409)["detail"])
        self.assertEqual(self.see(d["id"])["reviews"], [])

    def test_only_the_founder_makes_rules(self):
        self.drop(1)
        d = self.draft()
        url = f"/drafts/{d['id']}/review"
        self.sign_in("asha")
        self.post(url, {"verdict": "approved"})
        self.post(url, {"verdict": "rejected", "words": "never this", "always": True}, code=403)
        self.post("/designs", {"ids": ["layout:film"], "keep": True}, code=403)
        self.post("/designs/settle", {"about": "layout:film", "keep": True}, code=403)
        self.sign_in("ravi")
        self.post(url, {"verdict": "approved"}, code=403)
        self.assertEqual(self.get("/designs")["layouts"][0]["name"], "torn")


class TestDesigns(DesignBase):
    def film(self):
        return next(x for x in self.get("/designs")["layouts"] if x["name"] == "film")

    def test_keep_drop_and_change_your_mind(self):
        self.drop(1)
        d = self.draft(layout="film")
        self.assertEqual((self.film()["status"], self.film()["board"], self.film()["uses"]),
                         ("unreviewed", d["boards"][0], 1))
        self.post("/designs", {"ids": ["layout:film"], "keep": True, "words": "love the film"})
        self.assertEqual((self.film()["status"], self.film()["evidence"]), ("approved", "love the film"))
        self.post("/designs", {"ids": ["layout:film"], "keep": False})
        self.assertEqual(self.film()["status"], "rejected")
        [lesson] = self.get("/designs")["lessons"]
        self.assertEqual((lesson["status"], lesson["stance"]), ("rule", "avoid"))       # no conflict is left behind

    def test_the_numbered_boards(self):
        self.post("/designs", {"ids": ["direction:03"], "keep": True})
        got = {x["number"]: x["status"] for x in self.get("/designs")["directions"]}
        self.assertEqual(got, {"03": "approved", "33": "experimental"})
        self.post("/designs", {"ids": ["direction:99"], "keep": True}, code=409)
        self.post("/designs", {"ids": [], "keep": True}, code=400)
        self.post("/designs", {"ids": ["direction:03"]}, code=400)

    def test_settling_a_disagreement(self):
        rows = [{"about": "density:less", "verdict": v, "words": v, "post": v} for v in ("approved", "rejected")]
        (self.root / "pipeline" / "log.json").write_text(json.dumps(rows))
        self.assertEqual(self.get("/designs")["lessons"][0]["status"], "conflict")
        self.post("/designs/settle", {"about": "density:less", "keep": True, "words": "keep them calm"})
        self.assertEqual(self.get("/designs")["lessons"][0]["stance"], "prefer")
        self.post("/designs/settle", {"about": "layout:none", "keep": True}, code=409)


class TestAskedForInChat(DesignBase):
    def ask(self):
        self.drop(2)
        self.assertIn("drawing", self.org.request_post("dhruva", "our robotics workshop", "linkedin"))
        [p] = self.org.post_requests.values()
        self.assertTrue(p["open"])
        return p

    def finish(self):
        self.s.studio.drain()
        self.state.run_sync(lambda: None)                     # what the studio's thread handed to the organisation's

    def test_the_pipeline_draws_it_and_it_arrives_for_approval(self):
        p = self.ask()
        self.finish()
        self.assertFalse(p["open"])
        r = self.org.desk.requests[p["request"]]
        self.assertEqual((r.action.channel, r.status.value, len(r.media)), ("linkedin", "pending", 1))
        self.assertTrue(r.drafted_by.startswith("ai:social"))
        [d] = self.get("/drafts")["drafts"]
        self.assertEqual((d["stage"], d["request"], d["made_with"] in LAYOUTS), ("waiting", r.id, True))
        self.assertIn("ready for approval", self.tg.sent[-1][1])
        self.post(f"/drafts/{d['id']}/back")                  # and it can be changed like any other
        self.post(f"/drafts/{d['id']}", {"headline": "Our words"})
        self.finish()
        self.assertEqual(self.see(d["id"])["stage"], "ready")                 # not sent again by itself
        self.assertEqual(len(self.org.desk.requests), 1)

    def test_a_drawing_that_fails_still_ends_as_a_post(self):
        p = self.ask()

        def broken(*_a):
            raise PipelineError("no browser")
        self.s.pipeline.house = broken
        self.finish()
        self.assertFalse(p["open"])
        self.assertEqual(len(self.org.media.assets), 1)
        self.assertEqual(self.org.desk.requests[p["request"]].status.value, "pending")

    def test_deleted_before_it_was_drawn(self):
        p = self.ask()
        self.post(f"/drafts/{p['draft']}/delete")
        self.finish()
        self.assertEqual((p["open"], len(self.org.desk.requests)), (False, 0))

    def test_a_restart_between_drawing_and_sending(self):
        p = self.ask()
        self.s.on_org = lambda fn: None                       # the server stops before the organisation hears of it
        self.s.studio.drain()
        self.assertTrue(p["open"])
        self.addCleanup(self.s.stop)
        self.s.start()
        self.assertFalse(p["open"])
        self.assertEqual(len(self.org.desk.requests), 1)

    def test_checked_facts_are_kept_until_the_words_change(self):
        self.drop(1)
        d = self.s.studio.create("dhruva", brief="x", headline="We ran 12 workshops", caption="We ran 12 workshops",
                                 claims={"f1": 1}, written_by="Claude")
        self.s.studio.drain()
        self.assertEqual(self.s.studio.draft(d["id"])["claims"], {"f1": 1})
        self.post(f"/drafts/{d['id']}", {"caption": "Changed"})
        self.assertEqual(self.s.studio.draft(d["id"])["claims"], {})

    def test_without_the_pipeline_nothing_changes(self):
        (self.root / "engine" / "tools" / "house.py").unlink()
        self.assertIn("ready for approval", self.org.request_post("dhruva", "our robotics workshop"))


class TestPackCommands(unittest.TestCase):
    def test_reviews_need_a_pack_that_takes_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = fake_pack(Path(tmp) / "p")
            p = Pipeline(root, name="Anantam", about="x")
            self.assertEqual(p.standing(), {"designs": {}, "lessons": {}})
            (root / "pipeline" / "feedback.py").unlink()
            with self.assertRaises(PipelineError):
                p.review("x", "approved", "y")



class TestAskedInChat(Base):
    """ "Make a reel from yesterday's session", "write me a caption for the last session"."""

    def say(self, text):
        return self.org.dispatcher.handle(InboundMessage("telegram", "100", text=text)) or ""

    def work(self):
        self.org.deliver()
        return max(self.org.work.items.values(), key=lambda w: int(w.id[1:]))

    def test_the_words_people_use(self):
        for text, want in {
            "make a reel from yesterday's session": ("social.photos", "reel", "yesterday's session"),
            "make a reel": ("social.photos", "reel", "the last session"),
            "create a photo dump of the robotics day": ("social.photos", "dump", "the robotics day"),
            "please make an instagram carousel from the last workshop": ("social.photos", "dump", "the last workshop"),
        }.items():
            i = recognise(text)
            self.assertEqual((i.action, i.params["kind"], i.params["topic"]), want, text)
        i = recognise("write me a caption for the last session")
        self.assertEqual((i.action, i.params["topic"]), ("social.post", "the last session"))
        self.assertNotEqual(getattr(recognise("write a new caption for this post"), "action", ""), "social.post")

    def test_a_photo_dump_from_the_last_session(self):
        self.drop(5, "Older day", day="2026:11:02")
        self.drop(5, "Robotics Day", start=10)
        self.assertIn("Robotics Day", self.say("make a photo dump from the last session"))
        [d] = self.get("/drafts")["drafts"]
        self.assertEqual((d["kind"], self.s.lib.event(d["event"])["name"]), ("dump", "Robotics Day"))
        self.s.studio.drain()
        w = self.work()
        self.assertEqual(w.status.value, "needs_person")
        self.assertFalse(self.org.desk.pending())                       # nothing is sent until someone has looked
        self.post(f"/drafts/{d['id']}/submit")
        self.assertEqual(self.work().status.value, "needs_approval")

    def test_no_photos_from_that_day_says_so(self):
        self.drop(5, day="2025:11:02")
        self.say("make a reel from yesterday's session")
        w = self.work()
        self.assertEqual(w.status.value, "failed")
        self.assertIn("no photos from yesterday's session", w.note)
        self.assertEqual(self.get("/drafts")["drafts"], [])

    def test_a_caption_for_the_last_session_is_about_that_session(self):
        self.say("write me a caption for the last session")
        self.assertIn("no record of the last session", self.work().note)
        self.say("session done with 30 kids at Moonlight school")
        self.say("yes")
        self.say("write me a caption for the last session")
        [r] = self.org.post_requests.values()
        self.assertIn("Moonlight", r["topic"])


if __name__ == "__main__":
    unittest.main()
