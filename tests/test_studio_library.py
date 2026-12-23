"""The photo library: dropping many photos, sorting, scoring, throwing away, labels and search. Drawn pictures only."""
import csv
import io
import tempfile
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from app.studio.analyse import look, open_image, taken_at
from app.studio.intake import Intake, NotAPhoto
from app.studio.library import Library, folder_name
from app.studio.people import People
from app.studio.picker import choose, cleared_by, contract
from app.studio.vision import parse
from app.studio.xmp import packet, read_xmp, with_xmp


def scene(seed: int, size=(1200, 900), blur: float = 0, dark: float = 1.0) -> Image.Image:
    """A busy drawn scene: gradients, shapes and grain, different for every seed."""
    r = np.random.default_rng(seed)
    w, h = size
    base = np.zeros((h // 8, w // 8, 3), np.float32)
    ys, xs = np.mgrid[0:h // 8, 0:w // 8]
    for c in range(3):
        base[..., c] = 120 + 60 * np.sin(xs / (6 + 20 * r.random()) + r.random() * 6) \
            * np.cos(ys / (5 + 20 * r.random()))
    img = Image.fromarray(base.clip(0, 255).astype(np.uint8)).resize(size, Image.BICUBIC)
    d = ImageDraw.Draw(img)
    for _ in range(26):
        x, y = int(r.integers(0, w)), int(r.integers(0, h))
        a, b = int(r.integers(40, w // 4)), int(r.integers(40, h // 4))
        (d.rectangle if r.random() < 0.5 else d.ellipse)([x, y, x + a, y + b],
                                                          fill=tuple(int(v) for v in r.integers(10, 245, 3)))
    for _ in range(4000):                                    # small things with hard edges, as a real room has
        x, y, a = int(r.integers(0, w)), int(r.integers(0, h)), int(r.integers(3, 14))
        d.rectangle([x, y, x + a, y + a // 2 + 1], fill=tuple(int(v) for v in r.integers(0, 255, 3)))
    noise = r.integers(-14, 15, (h, w, 1), np.int16)
    img = Image.fromarray((np.asarray(img).astype(np.int16) + noise).clip(0, 255).astype(np.uint8))
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    return img.point(lambda v: int(v * dark)) if dark != 1.0 else img


def jpeg(img: Image.Image, taken: str = "", quality: int = 88, model: str = "TestCam") -> bytes:
    exif = Image.Exif()
    if taken:
        exif[0x0110] = model
        exif.get_ifd(0x8769)[0x9003] = taken
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, exif=exif)
    return buf.getvalue()


class NoFaces:
    """Looking for faces is slow and drawn pictures have none; tests that need it use the real reader."""
    installed = False
    found = ()

    def read(self, bgr, *, templates=False):
        return [(b, None) for b in self.found]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "photos"
        self.lib = Library(self.root)
        self.activities = []
        self.intake = Intake(self.lib, activities=lambda: self.activities, timezone_name="Asia/Kolkata",
                             faces=NoFaces())
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.lib.close)

    def drop(self, items, event="", day=""):
        bid = self.intake.batch("founder", event, day)
        out = []
        for name, data in items:
            f = self.intake.waiting_file(name)
            f.write_bytes(data)
            out.append(self.intake.accept(f, name, bid, by="founder"))
        return bid, out


class Dates(unittest.TestCase):
    now = datetime(2026, 12, 23, 12, 0)

    def test_where_the_date_comes_from(self):
        for name, exif, want, source in [
            ("x.jpg", {"taken": "2026:11:22 10:15:30"}, datetime(2026, 11, 22, 10, 15, 30), "camera"),
            ("IMG_20261122_101530.jpg", {}, datetime(2026, 11, 22, 10, 15, 30), "file name"),
            ("IMG-20261122-WA0007.jpg", {}, datetime(2026, 11, 22), "file name"),
            ("WhatsApp Image 2026-11-22 at 10.15.30.jpeg", {}, datetime(2026, 11, 22, 10, 15, 30), "file name"),
            ("DSC_0042.jpg", {}, datetime(2026, 11, 1), "file date"),
            ("99999999_1.jpg", {"taken": "0000:00:00 00:00:00"}, datetime(2026, 11, 1), "file date"),
        ]:
            with self.subTest(name):
                self.assertEqual(taken_at(name, exif, datetime(2026, 11, 1), self.now), (want, source))
        self.assertEqual(taken_at("a.jpg", {}, None, self.now), (self.now, "upload day"))

    def test_a_date_in_the_future_is_not_believed(self):
        self.assertEqual(taken_at("20991231.jpg", {}, None, self.now)[1], "upload day")


class Looking(unittest.TestCase):
    def test_good_beats_blurred_and_dark(self):
        good = look(scene(1))
        blurred, dark = look(scene(1, blur=9)), look(scene(1, dark=0.05))
        self.assertEqual(good.problems, [])
        self.assertGreater(good.score, 55)
        self.assertIn("too blurry", blurred.problems)
        self.assertTrue(dark.problems)
        self.assertGreater(good.score, blurred.score + 20)

    def test_screenshots_blanks_and_tiny_pictures(self):
        self.assertEqual(look(scene(2), name="Screenshot_20261122.png").problems, ["a screenshot"])
        flat = Image.new("RGB", (1200, 2000), (250, 250, 250))
        ImageDraw.Draw(flat).rectangle([100, 100, 900, 300], fill=(30, 90, 200))
        self.assertEqual(look(flat).kind, "screenshot")
        self.assertTrue(look(Image.new("RGB", (1600, 1200), (90, 80, 70))).problems)
        self.assertIn("too small", look(scene(3, (300, 200))).problems[0])

    def test_upright_and_flattened(self):
        buf = io.BytesIO()
        exif = Image.Exif()
        exif[0x0112] = 6                                    # held sideways
        scene(4, (800, 600)).save(buf, "JPEG", exif=exif)
        self.assertEqual(open_image(buf.getvalue()).size, (600, 800))


class Dropping(Base):
    def test_a_big_mixed_drop_is_sorted_dated_and_cleaned(self):
        items = [(f"IMG_{i}.jpg", jpeg(scene(i), f"2026:11:22 10:{i:02d}:00")) for i in range(8)]
        items += [(f"next_{i}.jpg", jpeg(scene(40 + i), f"2026:11:29 15:{i:02d}:00")) for i in range(4)]
        items += [("blurred.jpg", jpeg(scene(60, blur=10), "2026:11:22 11:00:00")),
                  ("Screenshot_20261122-101500.png", jpeg(scene(61)))]
        self.activities = [SimpleNamespace(id="a1", on=date(2026, 11, 22), description="Robotics workshop, Sector 15")]
        bid, _ = self.drop(items)
        self.assertEqual(self.intake.progress()["counts"]["waiting"], 14)
        self.intake.drain()
        s = self.intake.summary(bid)
        self.assertEqual((s["total"], s["waiting"], s["kept"], s["discarded"]), (14, 0, 12, 2))
        events = {e["name"]: e for e in self.lib.events()}
        self.assertEqual(events["Robotics workshop, Sector 15"]["photos"], 8)
        self.assertEqual(events["Robotics workshop, Sector 15"]["activity"], "activity:a1")
        self.assertEqual((events["Photos"]["photos"], events["Photos"]["day"]), (4, "2026-11-29"))
        folder = self.root / "library" / "2026" / "2026-11-22 Robotics workshop, Sector 15"
        files = sorted(folder.glob("*.jpg"))
        self.assertEqual(len(files), 8)
        self.assertRegex(files[0].name, r"^2026-11-22_1000_robotics-workshop-sector-15_q\d\d_[0-9a-f]{6}\.jpg$")
        rows = list(csv.DictReader(io.StringIO((folder / "photos.csv").read_text(encoding="utf-8-sig"))))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0]["date from"], "camera")

    def test_the_labels_are_inside_the_file_and_the_picture_is_untouched(self):
        data = jpeg(scene(5), "2026:11:22 10:00:00")
        _, got = self.drop([("a.jpg", data)], event="Finals & <Friends>")
        self.intake.drain()
        p = self.lib.photo(got[0]["id"])
        self.lib.update(p["id"], people=["Asha"], tags=["bench"])
        self.lib.file_away(p["id"])
        saved = self.lib.file(self.lib.photo(p["id"])).read_bytes()
        xmp = read_xmp(saved)
        for part in ("Finals &amp; &lt;Friends&gt;", "<rdf:li>Asha</rdf:li>", "<rdf:li>bench</rdf:li>", "xmp:Rating"):
            self.assertIn(part, xmp)
        self.assertEqual(np.asarray(Image.open(io.BytesIO(saved))).tobytes(),
                         np.asarray(Image.open(io.BytesIO(data))).tobytes())
        self.assertEqual(saved.count(b"http://ns.adobe.com/xap/1.0/\x00"), 1)
        self.assertEqual(Image.open(io.BytesIO(saved)).getexif()[0x0110], "TestCam")

    def test_the_same_file_twice_is_kept_once(self):
        data = jpeg(scene(6))
        _, a = self.drop([("a.jpg", data)])
        _, b = self.drop([("copy.jpg", data)])
        self.assertEqual((a[0]["status"], b[0]["status"]), ("waiting", "already here"))
        self.assertEqual(a[0]["id"], b[0]["id"])

    def test_of_a_burst_only_the_best_stays_unless_a_person_chose(self):
        img = scene(7)
        soft = img.filter(ImageFilter.GaussianBlur(0.6))
        _, got = self.drop([("1.jpg", jpeg(soft, "2026:11:22 10:00:00")), ("2.jpg", jpeg(img, "2026:11:22 10:00:02"))])
        self.intake.drain()
        first, second = (self.lib.photo(g["id"]) for g in got)
        self.assertEqual((first["status"], second["status"]), ("discarded", "kept"))
        self.assertEqual(first["same_as"], second["id"])
        self.lib.restore(first["id"])
        self.assertTrue(self.lib.file(self.lib.photo(first["id"])).exists())
        _, third = self.drop([("3.jpg", jpeg(img, "2026:11:22 10:00:03", quality=95))])
        self.intake.drain()
        self.assertEqual(self.lib.photo(first["id"])["status"], "kept")
        self.assertEqual(self.lib.photo(third[0]["id"])["status"], "discarded")

    def test_the_day_a_person_gave_is_used_when_the_camera_did_not_say(self):
        _, got = self.drop([("DSC1.jpg", jpeg(scene(8))), ("DSC2.jpg", jpeg(scene(9), "2026:10:04 09:00:00"))],
                           event="Launch day", day="2026-10-04")
        self.intake.drain()
        a = self.lib.photo(got[0]["id"])
        self.assertEqual((a["taken"][:10], a["taken_from"]), ("2026-10-04", "you"))
        self.assertEqual({e["name"]: e["photos"] for e in self.lib.events()}, {"Launch day": 2})

    def test_a_named_event_takes_the_day_most_photos_were_taken(self):
        self.drop([("a.jpg", jpeg(scene(10), "2026:10:03 23:59:00")),
                   *[(f"{i}.jpg", jpeg(scene(i), f"2026:10:04 09:{i}:00")) for i in range(11, 14)]], event="Finals")
        self.intake.drain()
        ev = self.lib.events()[0]
        self.assertEqual((ev["day"], ev["photos"]), ("2026-10-04", 4))
        self.assertEqual([d.name for d in (self.root / "library" / "2026").iterdir()], ["2026-10-04 Finals"])

    def test_one_broken_file_does_not_stop_the_rest(self):
        bid, _ = self.drop([("broken.jpg", b"not a photo at all"), ("ok.jpg", jpeg(scene(15)))])
        self.intake.drain()
        s = self.intake.summary(bid)
        self.assertEqual((s["failed"], s["kept"]), (1, 1))
        with self.assertRaises(NotAPhoto):
            self.drop([("notes.pdf", b"%PDF")])

    def test_zip_with_a_hostile_path(self):
        z = self.intake.waiting_file("dump.zip")
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("../../../evil.jpg", jpeg(scene(16)))
            f.writestr("day/IMG_20261122_101500.jpg", jpeg(scene(17)))
            f.writestr("__MACOSX/._x.jpg", b"junk")
            f.writestr("notes.txt", "hello")
        got = self.intake.accept_zip(z, self.intake.batch("founder"))
        self.assertEqual(got, {"waiting": 2, "already here": 0, "skipped": 2})
        self.assertFalse(z.exists())
        self.intake.drain()
        self.assertEqual(self.lib.counts()["kept"], 2)
        self.assertEqual(list(Path(self.tmp.name).glob("*.jpg")), [])
        bad = self.intake.waiting_file("bad.zip")
        bad.write_bytes(b"PK nope")
        with self.assertRaises(NotAPhoto):
            self.intake.accept_zip(bad, self.intake.batch("founder"))

    def test_watched_folders(self):
        own = self.root / "drop-here" / "Sports day"
        own.mkdir()
        (own / "a.jpg").write_bytes(jpeg(scene(18), "2026:09:01 10:00:00"))
        drive = Path(self.tmp.name) / "drive"
        drive.mkdir()
        (drive / "b.jpg").write_bytes(jpeg(scene(19), "2026:09:02 10:00:00"))
        self.intake.inboxes.append(drive)
        self.assertEqual(self.intake.scan_inboxes(), 0)             # first sight: it may still be copying
        self.assertEqual(self.intake.scan_inboxes(), 2)
        self.assertEqual(self.intake.scan_inboxes(), 0)
        self.assertEqual(list((self.root / "drop-here").iterdir()), [])      # ours is emptied
        self.assertTrue((drive / "b.jpg").exists())                          # theirs is left alone
        self.intake.drain()
        self.assertIn("Sports day", {e["name"] for e in self.lib.events()})

    def test_purge_after_thirty_days_and_restore_before(self):
        _, got = self.drop([("x.jpg", jpeg(scene(20, blur=12), "2026:11:22 10:00:00"))])
        self.intake.drain()
        pid = got[0]["id"]
        self.assertEqual(self.lib.photo(pid)["status"], "discarded")
        f = self.lib.file(self.lib.photo(pid))
        self.assertEqual(self.lib.purge(), 0)
        self.assertTrue(f.exists())
        self.lib.run("UPDATE photos SET discarded_at='2020-01-01T00:00:00+00:00'")
        self.assertEqual(self.lib.purge(), 1)
        self.assertFalse(f.exists())
        self.assertIsNone(self.lib.photo(pid))

    def test_background_thread_finishes_and_a_restart_carries_on(self):
        self.drop([(f"{i}.jpg", jpeg(scene(i, (1100, 900)))) for i in range(21, 24)])
        self.lib.close()
        self.lib = Library(self.root)
        self.addCleanup(self.lib.close)
        again = Intake(self.lib)                 # the real face finder
        again.start()
        import time
        end = time.monotonic() + 30
        while self.lib.counts()["waiting"] and time.monotonic() < end:
            time.sleep(0.05)
        again.stop()
        self.assertEqual(self.lib.counts()["waiting"], 0)
        self.assertEqual(self.lib.counts()["failed"], 0)


class Finding(Base):
    def setUp(self):
        super().setUp()
        self.drop([(f"w{i}.jpg", jpeg(scene(i), f"2026:11:22 10:{i:02d}:00")) for i in range(6)], event="Workshop")
        self.drop([(f"r{i}.jpg", jpeg(scene(i), f"2026:12:01 10:{i:02d}:00")) for i in range(30, 34)], event="Race day")
        self.intake.drain()

    def test_search_filters_and_sorting(self):
        self.assertEqual(self.lib.find(text="race")[1], 4)
        self.assertEqual(self.lib.find(text="100%")[1], 0)
        best, _ = self.lib.find(sort="best")
        self.assertEqual([p["score"] for p in best], sorted((p["score"] for p in best), reverse=True))
        pid = best[0]["id"]
        self.lib.update(pid, people=["Asha"], favourite=1)
        self.assertEqual([p["id"] for p in self.lib.find(person="Asha")[0]], [pid])
        self.assertEqual(self.lib.find(favourite=True)[1], 1)
        with self.assertRaises(ValueError):
            self.lib.update(pid, **{"sha": "x"})

    def test_choosing_photos_for_a_post(self):
        got = choose(self.lib, brief="race day recap", count=3)
        race = next(e["id"] for e in self.lib.events() if e["name"] == "Race day")
        self.assertEqual({p["event"] for p in got["selected"]}, {race})
        self.assertEqual(len(got["selected"]), 3)
        self.assertIn("others scored higher", {x["why"] for x in got["left_out"]})
        first = got["selected"][0]
        self.lib.update(first["id"], used=3)
        again = choose(self.lib, event=race, count=3)
        self.assertNotIn(first["id"], [p["id"] for p in again["selected"]])

    def test_consent_is_never_assumed(self):
        p = self.lib.find()[0][0]
        ev = self.lib.event(p["event"])
        self.assertIsNone(cleared_by(p, ev, {}))
        ok = SimpleNamespace(scopes={"social"})
        self.assertEqual(cleared_by(p, ev, {f"class:event-{ev['id']}": ok}), f"class:event-{ev['id']}")
        self.assertIsNone(cleared_by(p, ev, {f"class:event-{ev['id']}": SimpleNamespace(scopes={"press"})}))
        self.lib.update(p["id"], faces=2, people=["Asha"])
        c = contract(self.lib, self.lib.photo(p["id"]), cleared=False, ref="P1")
        self.assertTrue(c["faces_blurred"])
        self.assertNotIn("Asha", str(c))

    def test_people_names_and_forgetting(self):
        people = People(self.lib)
        a, b = self.lib.find()[0][:2]
        v = np.zeros(128, np.float32)
        v[0] = 1
        near = v.copy()
        near[1] = 0.3
        near /= np.linalg.norm(near)
        self.assertFalse(people.grouping)
        people.switch(True)
        people.record(a["id"], [((10, 10, 50, 50), v.tobytes())])
        people.record(b["id"], [((10, 10, 50, 50), near.tobytes())])
        groups = people.groups()
        self.assertEqual((len(groups), groups[0]["photos"]), (1, 2))
        self.assertEqual(len(people.name_faces(groups[0]["faces"], " Asha  <b>")), 2)
        self.assertEqual(people.named(), [{"name": "Asha b", "photos": 2}])
        self.assertEqual(people.record(b["id"], [((1, 1, 5, 5), near.tobytes())]), ["Asha b"])
        self.assertEqual(len(people.forget("asha b")), 2)
        self.assertEqual(self.lib.rows("SELECT * FROM faces"), [])
        self.assertEqual(self.lib.photo(a["id"])["people"], [])


class Small(unittest.TestCase):
    def test_folder_names_are_safe_everywhere(self):
        self.assertEqual(folder_name('a/b\\c:d*?"<>|. '), "a b c d")
        self.assertEqual(folder_name("..."), "Photos")

    def test_xmp_replaces_and_refuses(self):
        j = jpeg(scene(1, (400, 300)))
        twice = with_xmp(with_xmp(j, packet(title="one")), packet(title="two"))
        self.assertIn("two", read_xmp(twice))
        self.assertNotIn("one<", read_xmp(twice))
        with self.assertRaises(ValueError):
            with_xmp(b"nope", b"")

    def test_vision_answers(self):
        got = parse('<think>hm</think>```json\n{"category":"Race","description":"A car on a track","tags":'
                    '["Car","car"],"useful":"8","problem":""}```')
        self.assertEqual((got["category"], got["tags"], got["useful"]), ("race", ["car"], 8.0))
        self.assertIsNone(parse("I can't help"))
        self.assertEqual(parse('{"category":"spaceship","useful":99}')["category"], "other")


if __name__ == "__main__":
    unittest.main()
