"""Hinglish requests, long and short, and the sentences that must never start anything."""
import unittest

from app.pa.hinglish import to_english
from app.pa.intents import recognise
from tests.test_plain import build, say

REQUESTS = (
    ("kal ke robotics workshop ke baare mein ek achha sa instagram post bana do yaar", "social.post",
     {"topic": "robotics workshop", "channel": "instagram"}),
    ("arthur zara linkedin ke liye hamare naye mentors ke baare mein ek professional post likh do", "social.post",
     {"topic": "our new mentors", "channel": "linkedin"}),
    ("ek post banao Noida mein hue workshop ke baare mein", "social.post", {"topic": "workshop in Noida"}),
    ("mujhe solar energy par ek post chahiye", "social.post", {"topic": "solar energy"}),
    ("kal ke session ki photos se ek reel bana do", "social.photos", {"kind": "reel", "topic": "yesterday's session"}),
    ("Mrs Sharma ko workshop ke baare mein ek mail likh do", "outreach.email", {"to": "Mrs Sharma"}),
    ("DPS ke principal ko hamare robotics programme ke liye email bhejo", "outreach.email", {"to": "DPS principal"}),
    ("robotics workshop ke liye naye sponsors dhoondo", "sponsorship.start",
     {"goal": "find sponsors for robotics workshop"}),
    ("Noida mein naye schools dhoondh lo", "partnerships.start", {"goal": "find schools in Noida"}),
    ("humein science kits ke liye funding chahiye", "sponsorship.start", {}),
    ("agle hafte ke posts ka plan bana do", "social.plan", {}),
    ("is hafte ki instagram report dikhao", "analyst.report", {}),
    ("followers badhane ke liye ek strategy banao", "strategist.plan", {}),
    ("instagram ke followers badhao", "goal", {}),
    ("hamare hackathon par ek article likho", "pr.story", {"about": "our hackathon"}),
    ("hamare pitch par feedback do", "critic.review", {"about": "our pitch"}),
    ("kya pending hai", "ask.waiting", {}),
    ("kya kaam chal raha hai", "ask.work", {}),
    ("humne posting ke baare mein kya decide kiya tha", "ask.decisions", {}),
)
NOTHING = ("session ho gaya, 26 bachche aaye the", "shayad sponsors dhoondne chahiye", "sponsors mat dhoondo",
           "hum schools dhoondte hain", "kal workshop hai Noida mein", "bachchon ko robotics sikhana hai",
           "kitne bachche aaye the kal", "soch raha hoon ek post banao robotics ke baare mein",
           "humne post bana diya", "make a post about robotics", "notes: post banao robotics ke baare mein")


class TestHinglish(unittest.TestCase):
    def test_requests(self):
        for text, action, params in REQUESTS:
            got = recognise(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got.action, action, text)
            self.assertLessEqual(params.items(), got.params.items(), text)

    def test_nothing_starts(self):
        for text in NOTHING:
            self.assertIsNone(to_english(text), text)

    def test_everyday_things_in_chat(self):
        org, _ = build()
        say(org, "session done, 30 kids")
        say(org, "yes")
        self.assertIn("30 students", say(org, "is mahine kitne bachche tak pahunche"))
        self.assertIn("Added", say(org, "markers meri list mein daal do"))
        self.assertIn("On your list: markers", say(org, "aaj mera kya kaam hai"))
        self.assertIn("Passed on to asha", say(org, "Asha ko bolo ki posters print kare friday tak"))
        self.assertIn("Set for", say(org, "post ko friday 6 baje daal dena"))

    def test_a_report_is_still_a_report(self):
        org, _ = build()
        self.assertIn("Confirm 26 students", say(org, "session ho gaya, 26 bachche aaye the"))


if __name__ == "__main__":
    unittest.main()
