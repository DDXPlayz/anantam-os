"""What works with no AI at all: posts, changes, meeting notes, emails (ADR-0022)."""
import os
import tempfile
import unittest

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.outreach import parse_campaign
from app.departments.plans import parse_letter
from app.departments.social import grounded
from app.plain import edits, minutes, pitch, posts
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

ORG, ABOUT, TAGS = "Anantam", "a student-led nonprofit", "#STEMForAll #Anantam"
POST = ("26 students joined our session on robotics. A robot does what you tell it.\n\nWhat would you build? Tell us "
        "below.\n\n#STEMForAll #LearningByDoing #Anantam")


def build(**extra):
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), **extra)
    tg = FakeSender()
    return build_org(Settings(), env=env, senders={"telegram": tg}), tg


def say(org, text="", button=None):
    r = org.dispatcher.handle(InboundMessage("telegram", "100", text=text, button_reply=button)) or ""
    org.deliver()
    return r


class TestPosts(unittest.TestCase):
    def session(self, note, count=26, recent=(), channel="instagram"):
        return posts.session_post(ORG, ABOUT, TAGS, channel, count=count, note=note, recent=recent, seed="s")

    def test_twenty_in_a_row_never_repeat_the_last_ones(self):
        recent = []
        for _ in range(20):
            recent.insert(0, self.session("robotics session, 26 students", recent=recent))
        for i in range(20):
            self.assertNotIn(recent[i], recent[i + 1:i + 12])
            if i < 19:
                self.assertNotEqual(recent[i].split(".")[0], recent[i + 1].split(".")[0])

    def test_about_the_session_but_never_quotes_the_report(self):
        t = self.session("robotics with 26 kids at Moonlight School, Rohan won, 14 cars built")
        self.assertIn("robot", t.lower())
        for private in ("Rohan", "Moonlight", "14"):
            self.assertNotIn(private, t)
        self.assertTrue(grounded(t, {26}))

    def test_what_did_not_happen_is_not_claimed(self):
        self.assertNotIn("wind tunnel", self.session("26 students. The wind tunnel was cancelled").lower())
        self.assertNotIn("electronics", self.session("session led by Asha").lower())

    def test_x_fits_and_3d_is_not_a_number(self):
        for topic in ("our workshop", "a very long topic " * 30):
            self.assertLessEqual(len(posts.topic_post(ORG, ABOUT, TAGS, "x", topic)), 270)
        self.assertTrue(grounded(self.session("3d printing", count=None), set()))

    def test_requests_get_the_right_kind_of_post(self):
        for topic, words in (("thank you to our volunteers", "Thank you to our volunteers."),
                             ("Diwali", "Happy Diwali"), ("volunteers wanted for January", "message"),
                             ("our solar workshop", "energy")):
            self.assertIn(words.lower(), posts.topic_post(ORG, ABOUT, TAGS, "instagram", topic).lower(), topic)

    def test_two_sessions_in_chat_read_differently(self):
        org, _ = build()
        for text in ("robotics session done, 26 students", "robotics session done, 31 students"):
            say(org, text)
            say(org, "yes")
        a, b = (r.draft for r in org.desk.pending())
        self.assertNotEqual(a.replace("26", "N"), b.replace("31", "N"))

    def test_thanking_is_kept_in_the_request(self):
        org, _ = build()
        say(org, "write a post thanking our volunteers")
        self.assertIn("Thank you to our volunteers", org.desk.pending()[0].draft)


class TestEdits(unittest.TestCase):
    def check(self, note, *, has=(), gone=(), exact=None):
        e = edits.edit(POST, note)
        self.assertFalse(e.left, note)
        for w in has:
            self.assertIn(w, e.text, note)
        for w in gone:
            self.assertNotIn(w, e.text, note)
        if exact is not None:
            self.assertEqual(e.exact, exact, note)
        return e

    def test_exact_changes(self):
        self.check("no hashtags", gone=["#"], exact=True)
        self.check("remove the last line", has=["#STEMForAll"], gone=["What would you build"], exact=True)
        self.check("change students to learners", has=["26 learners"], exact=True)
        self.check('replace "Tell us below" with "Write to us"', has=["Write to us."], exact=True)
        self.check("add a line saying come and see us", has=["Come and see us.\n\n#STEMForAll"], exact=True)
        self.check("add #Robotics", has=["#Anantam #Robotics"], exact=True)
        self.check("use fewer hashtags", has=["#STEMForAll"], gone=["#Anantam", "#fewer"], exact=True)
        self.check("remove the number", has=["Our students"], gone=["26"], exact=True)

    def test_style_and_several_at_once(self):
        self.assertLess(len(self.check("make it shorter", has=["26"], exact=False).text), len(POST))
        self.check("shorter and remove the hashtags", gone=["#", "A robot does"])
        self.assertLessEqual(len(edits.split_tags(self.check("under 12 words").text)[0].split()), 12)
        self.check("thoda chhota karo", gone=["A robot does"])

    def test_the_rest_is_handed_back(self):
        e = edits.edit(POST, "make it funnier and remove the hashtags")
        self.assertEqual((e.left, "#" in e.text), (["make it funnier"], False))
        self.assertTrue(edits.edit(POST, "rewrite it").again)

    def test_email_keeps_greeting_question_and_signature(self):
        body = parse_campaign(pitch.campaign("csr", "x", org=ORG, about=ABOUT, signoff="Team Anantam"))["BODY"]
        short = edits.edit(body, "make it shorter", email=True).text
        self.assertLess(len(short), len(body))
        for w in ("Hi {first_name},", "{why_line}", "15 minutes", "Team Anantam"):
            self.assertIn(w, short)

    def test_in_chat(self):
        org, tg = build()
        say(org, "robotics session done, 26 students")
        say(org, "yes")
        first = org.desk.pending()[0].draft
        say(org, "hashtags hata do")
        self.assertNotIn("#", org.desk.pending()[0].draft)
        say(org, "change 26 to 40")
        self.assertIn("26", org.desk.pending()[0].draft)
        self.assertTrue(any("isn't confirmed" in t for _, t, _ in tg.sent))
        say(org, "rewrite it")
        self.assertNotEqual(org.desk.pending()[0].draft, first)
        self.assertEqual(len(org.desk.pending()), 1)


class TestMinutes(unittest.TestCase):
    def test_sorted_by_what_was_said(self):
        m = minutes.read("Dhruva: Hi everyone\nDhruva: We decided to post daily and Asha will write the captions.\n"
                         "Riya: I'll call the school by Friday.\nAsha: We haven't decided the date yet.\n"
                         "Riya: we should pitch two CSR teams\nAsha: The wind tunnel was the best part.")
        self.assertEqual(m.decisions, ["Post daily"])
        self.assertEqual(m.todo, ["Asha will write the captions", "Riya: call the school by Friday",
                                  "Pitch two CSR teams"])
        self.assertEqual(m.open, ["We haven't decided the date yet"])
        self.assertEqual(m.said, ["The wind tunnel was the best part"])

    def test_headings(self):
        m = minutes.read("Attendees: A, B\nDecisions:\n- Blue is our colour\nAction items\n1. Kits from Riya\n"
                         "Open questions:\n- LinkedIn")
        self.assertEqual((m.decisions, m.todo, m.open, m.said),
                         (["Blue is our colour"], ["Kits from Riya"], ["LinkedIn"], []))

    def test_long_talk_says_what_it_left_out(self):
        m = minutes.read("\n".join(f"The day number {i} went along quite well" for i in range(40)))
        self.assertEqual(len(m.said) + m.left_out, 40)
        self.assertIn("left out", m.summary())

    def test_decision_card_and_recap_without_ai(self):
        org, tg = build()
        r = say(org, "notes: we decided to post daily; Riya to call the school")
        self.assertIn("1 decided, 1 to do", r)
        self.assertTrue(any("Decision in the notes: Post daily" in t for _, t, _ in tg.sent))
        self.assertFalse([f for f in org.facts.all() if f.kind == "decision"])       # until a person says so
        self.assertIn("Riya: call the school", say(org, "summarise the last meeting"))


class TestEmails(unittest.TestCase):
    def test_every_audience_can_be_read_back(self):
        for kind in (*pitch.ASKS, "other"):
            for together in (True, False):
                t = pitch.campaign(kind, "robotics", org=ORG, about=ABOUT, signoff="Team", partnership=together)
                self.assertIsNotNone(parse_campaign(t), kind)
        for why in ("thank you: hosting us", "invitation: our showcase", "our workshop", "apology: the delay"):
            self.assertIsNotNone(parse_letter(pitch.letter("Mrs Rao", why, org=ORG, about=ABOUT, signoff="Team")))

    def test_notes_are_turned_towards_the_reader(self):
        self.assertEqual(pitch.yours("their CSR funds labs and they visit"), "Your CSR funds labs and you visit.")

    def test_plain_pitch_only_when_no_claude_will_come(self):
        org, _ = build()                                       # the worker is off: a person's Claude Code picks it up
        say(org, "campaign: Kits | csr | robotics kits")
        self.assertFalse(org.desk.pending())
        self.assertEqual(len(org.lane.queued()), 1)
        org.lane_worker.mode, org.lane_worker.runner = "auto", lambda job: "x"        # Claude is there, maybe resting
        self.assertEqual(org.write_plain(), 0)
        org.lane_worker.runner = None
        self.assertEqual(org.write_plain(), 1)
        r = org.desk.pending()[0]
        self.assertIn("no AI", r.drafted_by)
        self.assertFalse(org.gate.approved_campaigns)

    def test_change_a_plain_pitch(self):
        org, _ = build()
        org.lane_worker.mode, org.lane_worker.runner = "auto", None
        self.assertIn("plain version", say(org, "campaign: Kits | csr | robotics kits"))
        first = org.desk.pending()[0]
        say(org, button=f"changes:{first.id}")
        say(org, "change the subject to Kits for students; shorter")
        new = org.desk.pending()[0]
        self.assertIn("Subject: Kits for students", new.draft)
        self.assertLess(len(new.draft), len(first.draft))
        self.assertFalse(org.lane.queued())

    def test_letter_is_ready_at_once(self):
        org, _ = build()
        org.lane_worker.mode, org.lane_worker.runner = "auto", None
        self.assertIn("approval", say(org, "Mrs Sharma ko thank you mail bhej do"))
        r = org.desk.pending()[0]
        self.assertIn("Dear Mrs Sharma", r.draft)
        say(org, button=f"changes:{r.id}")
        say(org, 'replace "[what you are thanking them for]" with "hosting us"')
        org.work.advance()
        org.write_plain()
        org.work.advance()
        self.assertIn("Thank you for hosting us.", org.desk.pending()[0].draft)


if __name__ == "__main__":
    unittest.main()
