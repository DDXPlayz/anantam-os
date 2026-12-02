"""Trend scout: sourced trends only, expiry, awareness days, and use in plans and reel hand-offs."""
import unittest
from datetime import date, datetime, timedelta, timezone

from app.channels.model import InboundMessage
from app.departments.trends import KEEP_DAYS, Trend, upcoming_days
from tests.test_brain import build

RESULT = """Here's what I found.
TREND: Before/after build reels | Show a kit going from parts to a running car | https://example.org/a
TREND: Carousel 'what we learned' | Five slides of lessons from a session | https://example.org/b
AUDIO: Sunny Day - Some Artist | upbeat build montage | https://example.org/c
AUDIO: Made Up Song | no link given |
TREND: Unsourced idea | should be dropped | http://insecure.example
"""


class Scout(unittest.TestCase):
    def setUp(self):
        self.org, _ = build()

    def run_lane(self):
        self.org.trends.weekly(datetime.now(timezone.utc))
        job = self.org.lane.claim_next()
        self.assertEqual(job.kind, "social.trends")
        self.assertIn("Never invent a sound name", job.instructions)
        self.org.lane.complete(job.id, RESULT)

    def test_only_sourced_items_kept(self):
        self.run_lane()
        names = [t.name for t in self.org.trends.items]
        self.assertEqual(names, ["Before/after build reels", "Carousel 'what we learned'", "Sunny Day - Some Artist"])

    def test_expiry(self):
        self.run_lane()
        later = date.today() + timedelta(days=KEEP_DAYS + 2)
        self.assertEqual(self.org.trends.current(later), [])

    def test_feeds_post_context_and_reel_steps(self):
        self.run_lane()
        self.assertIn("Before/after build reels", self.org.social.context_extra()
                      if self.org.social.context_extra else self.org.planner.context())
        self.assertIn("Sunny Day - Some Artist", self.org.publisher._sound_step())

    def test_no_sounds_falls_back(self):
        self.assertIn("open Trending", self.org.publisher._sound_step())

    def test_chat(self):
        self.run_lane()
        reply = self.org.dispatcher.handle(InboundMessage("telegram", "100", text="trends"))
        self.assertIn("Sound: Sunny Day", reply)

    def test_survives_restart(self):
        t = Trend("audio", "X", "y", "https://z")
        self.assertEqual(Trend(**t.__dict__), t)


class AwarenessDays(unittest.TestCase):
    def test_upcoming_across_new_year(self):
        names = [n for _, n in upcoming_days(date(2026, 12, 20), within=40)]
        self.assertEqual(names[0], "National Mathematics Day (India)")
        self.assertIn("National Youth Day (India)", names)
        self.assertIn("International Day of Education", names)

    def test_none_outside_window(self):
        self.assertEqual(upcoming_days(date(2026, 3, 1), within=10), [])


if __name__ == "__main__":
    unittest.main()
