"""Photographed pages, scans and PDFs: read on this computer, kept only when asked (ADR-0024)."""

import io
import threading
import unittest
from unittest import mock

from PIL import Image, ImageDraw, ImageFont

from app.channels.model import InboundMessage
from app.core.facts import Sensitivity
from app.media import pages
from app.media.pages import MARK, Page, about_children, read
from app.router.policy import CallResult
from tests.test_reliability import Org

LETTER = [
    "Minutes of the meeting, 12 December",
    "1. Buy 40 balsa sheets by Friday.",
    "2. Asha calls the Sector 15 school.",
    "3. Budget approved: Rs 12,500",
]


def picture(lines, turn=0, size=(1100, 800), kind="JPEG") -> bytes:
    img = Image.new("RGB", size, "white")
    d, font = ImageDraw.Draw(img), ImageFont.load_default(34)
    for i, ln in enumerate(lines):
        d.text((90, 90 + i * 90), ln, font=font, fill="black")
    out = io.BytesIO()
    img.rotate(turn, expand=True, fillcolor="#666").save(out, kind)
    return out.getvalue()


class Reader(unittest.TestCase):
    def test_reads_a_photo_at_an_angle_upside_down_and_sideways(self):
        for turn in (0, 4, 180, 90):
            page = read(picture(LETTER, turn), "photo.jpg")
            self.assertEqual(page.problem, "", turn)
            self.assertEqual([" ".join(ln.split()) for ln in page.text.splitlines()], LETTER, turn)
            self.assertGreater(page.sure, pages.SURE)

    def test_columns_stay_on_their_line(self):
        img = Image.new("RGB", (1000, 400), "white")
        d, font = ImageDraw.Draw(img), ImageFont.load_default(34)
        for y, row in ((60, ("Item", "Cost")), (160, ("Glue", "320"))):
            for x, cell in zip((60, 700), row, strict=True):
                d.text((x, y), cell, font=font, fill="black")
        out = io.BytesIO()
        img.save(out, "PNG")
        self.assertEqual(
            [ln.split() for ln in read(out.getvalue()).text.splitlines()], [["Item", "Cost"], ["Glue", "320"]]
        )

    def test_scanned_pdf_with_two_pages(self):
        a, b = (Image.open(io.BytesIO(picture(x))) for x in (LETTER, ["Second page here", "The end of it"]))
        out = io.BytesIO()
        a.save(out, "PDF", save_all=True, append_images=[b], resolution=100)
        page = read(out.getvalue(), "scan.pdf")
        self.assertEqual((page.pages, page.of), (2, 2))
        self.assertIn("balsa sheets", page.text)
        self.assertIn("[page 2]\nSecond page here", page.text)

    def test_blank_and_broken_files_are_said_so(self):
        self.assertIn("can't find any text", read(picture([])).problem)
        self.assertIn("couldn't open that picture", read(b"not a picture", "a.jpg").problem)
        self.assertIn("couldn't open that PDF", read(b"%PDF-1.4 rubbish", "a.pdf").problem)
        self.assertIn("20 MB", read(b"x" * (pages.MAX_BYTES + 1)).problem)

    def test_unsure_page_goes_only_to_a_route_on_our_own_machine(self):
        calls = []

        class Local:
            def candidates(self, cap, sensitivity, priority):
                calls.append(sensitivity)
                return ["pc-vision"]

            def call(self, cap, sensitivity, payload, priority=None):
                calls.append(sensitivity)
                return mock.Mock(spec=CallResult, output="Handwritten note: call Priya")

        with mock.patch.object(pages, "scan", return_value=(["Hnd wrtn"], 0.4)):
            page = read(picture(LETTER), "note.jpg", Local())
        self.assertEqual((page.text, page.how), ("Handwritten note: call Priya", "vision"))
        self.assertEqual(set(calls), {Sensitivity.PARTICIPANT})

    def test_lists_of_children_are_recognised(self):
        self.assertTrue(about_children("Attendance sheet\n1 Someone"))
        self.assertTrue(about_children("\n".join(f"{i}. Asha Kumar{'abcdef'[i]}" for i in range(6))))
        self.assertFalse(about_children("\n".join(LETTER)))


class InChat(Org):
    def setUp(self):
        super().setUp()
        self.files = {"p1": b"photo"}
        self.org.senders["telegram"].download = lambda fid: self.files[fid]
        self.page = Page("\n".join(LETTER))
        self.org.page_reader = lambda data, name, router: self.page

    def ask(self, text="", **kw):
        return self.say(self.org, text, **kw)

    def photo(self, text=""):
        return self.ask(text, media_ids=["p1"], media_kinds=["image"], file_names=[""])

    def test_photo_with_read_this(self):
        for words in ("read this", "What does this say?", "scan", "isme kya likha hai", "Arthur, read this letter"):
            reply = self.photo(words)
            self.assertIn("balsa sheets", reply, words)
        self.assertFalse(self.org.dispatcher.activities)  # never taken for a session report

    def test_read_it_after_the_photo_takes_back_the_session(self):
        self.assertIn("Recorded", self.photo())
        self.assertEqual(len(self.org.dispatcher.activities), 1)
        self.assertIn("balsa sheets", self.ask("read it"))
        self.assertFalse(self.org.dispatcher.activities)
        self.assertFalse(self.org.media_pending)
        self.assertFalse(self.org.dispatcher.pending_intake)

    def test_a_real_session_report_is_left_alone(self):
        reply = self.photo("session done, 30 kids")
        self.assertIn("Confirm 30 students", reply)
        self.ask("yes")
        self.photo()
        self.assertIn("balsa sheets", self.ask("read it"))
        self.assertEqual(len(self.org.dispatcher.activities), 1)

    def test_pdf_is_read_but_not_when_it_comes_with_a_report(self):
        doc = dict(media_ids=["p1"], media_kinds=["document"], file_names=["CSR brochure.pdf"])
        self.assertIn("I've read CSR brochure.pdf", self.ask("", **doc))
        self.assertIn("balsa sheets", self.ask("here is their brochure", **doc))
        self.assertNotIn("balsa sheets", self.ask("session done, 30 kids", **doc))

    def test_keep_find_and_forget_survive_a_restart(self):
        self.photo("read this")
        self.assertIn("Saved as page 1: Rent letter", self.ask("keep this page as Rent letter"))
        org = self.build()
        self.assertIn("page 1: Rent letter", self.say(org, "pages"))
        self.assertIn("Sector 15", self.say(org, "find sector 15 in my pages"))
        self.assertIn("12,500", self.say(org, "page 1"))
        other = org.dispatcher.handle(InboundMessage("telegram", "200", text="pages"))
        self.assertNotIn("Rent", other)
        self.assertIn("Deleted", self.say(org, "forget page 1"))
        self.assertIn("No saved pages", self.say(self.build(), "pages"))

    def test_undo_deletes_the_copy_and_is_honest_about_a_deleted_page(self):
        self.photo("read this")
        self.ask("keep this page as Rent letter")
        self.assertIn("The copy is deleted", self.ask("undo"))
        self.assertIn("No saved pages", self.ask("pages"))
        self.photo("read this")
        self.ask("keep this page as Rent letter")
        self.ask("forget page 1")
        self.assertIn("no copy is kept", self.ask("undo"))

    def test_nobody_waits_while_a_page_is_read(self):
        from app.core.floor import Floor
        floor, reading, go_on = Floor(), threading.Event(), threading.Event()

        def slow(data, name, router):
            reading.set()
            go_on.wait(5)
            return self.page
        self.org.page_reader = slow
        page = floor.submit(self.photo, "read this")
        self.assertTrue(reading.wait(5))
        try:
            self.assertEqual(floor.submit(lambda: "answered").result(timeout=2), "answered")
        finally:
            go_on.set()
        self.assertIn("balsa sheets", page.result(timeout=5))
        floor.shutdown()

    def test_nothing_is_kept_unless_asked(self):
        self.photo("read this")
        self.org.save_state()
        with open(self.env["AOS_DB_PATH"], "rb") as f:
            self.assertNotIn(b"balsa", f.read())

    def test_notes_from_the_page(self):
        self.photo("read this")
        self.assertIn("Items sent to departments", self.ask("notes from this page"))
        self.assertTrue(any("balsa" in b.text for b in self.org.backlog.values()))

    def test_a_list_of_children_never_becomes_notes(self):
        self.page = Page("Attendance sheet\nRiya Sharma\nAman Verma")
        self.assertNotIn("Notes from this page", self.photo("read this"))
        self.assertIn("won't pass it", self.ask("notes from this page"))
        self.assertFalse(self.org.backlog)

    def test_unsure_reading_says_so_and_the_text_comes_after_the_mark(self):
        self.page = Page("smudged words", sure=0.5)
        reply = self.photo("read this")
        self.assertIn("I'm not sure", reply)
        self.assertLess(reply.index("I'm not sure"), reply.index(MARK))
        self.assertLess(reply.index(MARK), reply.index("smudged"))


class OnTheScreen(unittest.TestCase):
    def test_upload_needs_the_page_token_and_answers_in_the_conversation(self):
        from fastapi.testclient import TestClient

        from app.dashboard.auth import COOKIE, csrf_token
        from app.demo import build_demo

        app, state, org = build_demo()
        client = TestClient(app, base_url="http://127.0.0.1:8000")
        token = state.auth.issue_link_token("founder")
        client.cookies.set(COOKIE, state.auth.redeem(token))
        body = picture(LETTER)
        url = "/dashboard/talk/page?name=letter.jpg"
        self.assertEqual(client.post(url, content=body).status_code, 403)
        head = {"X-CSRF": csrf_token(state.auth, client.cookies.get(COOKIE))}
        got = client.post(url, content=body, headers=head)
        self.assertEqual(got.status_code, 200, got.text)
        self.assertIn("Sector 15 school", got.json()["messages"][0])
        self.assertEqual(client.post(url, content=b"", headers=head).status_code, 400)
        said = client.post("/dashboard/talk", json={"text": "keep this page as Minutes"}, headers=head).json()
        self.assertIn("Saved as page 1", said["messages"][0])

    def test_screens_never_speak_the_page(self):
        for name in ("arthur-command-center.html", "arthur-mobile.html", "arthur-notch.html"):
            with open(f"app/dashboard/{name}", encoding="utf-8") as f:
                self.assertIn(f"split('{MARK}')[0]", f.read(), name)


if __name__ == "__main__":
    unittest.main()
