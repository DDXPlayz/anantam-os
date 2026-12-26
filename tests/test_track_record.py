"""The track record: loaded from a private file, used only after the founder confirms, flagged claims never.
Every fact here is made up."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.facts import FactStore, Status, VerificationError
from app.departments.track_record import TrackRecord, TrackRecordError, read
from app.wiring import build_org
from app.wiring_brain import org_status
from app.wiring_growth import org_context, pitch_context
from tests.test_developer import ENV
from tests.test_e2e_loop import FakeSender


def fact(subject, kind, value, **kw):
    return {"subject": f"history:{subject}", "kind": kind, "value": value, "source": "sample.pdf",
            "writer": "import:sample", "status": "sourced", "sensitivity": "internal", **kw}


FACTS = [
    fact("activity:kite-fair", "title", "Kite Fair for grades 6-8", sensitivity="public"),
    fact("activity:kite-fair", "participant_count", 340, use="quote", approximate=True, claim_level=1),
    fact("activity:kite-fair", "place", "Sample Hall"),
    fact("activity:lantern-lab", "title", "Lantern Lab weekend", sensitivity="public"),
    fact("activity:lantern-lab", "participant_count", 75, use="quote", approximate=True, claim_level=1),
    fact("sponsor:Sample Traders", "sponsor_tier", "gold"),
    fact("sponsor:Sample Traders", "money", "$98,765", sensitivity="confidential", use="quote"),
    fact("media", "audience_total", "55.5M", status="disputed", use="quote"),
    fact("green", "trees", "4321 trees", use="hold", hold_reason="no receipt"),
    fact("outreach", "participant_count", "2,750 students and neighbours", use="quote", claim_level=1),
]
SECRETS = ("98,765", "55.5M", "4321")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "history.json")
        self.write(FACTS)
        self.env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(self.dir, "a.db"),
                        TRACK_RECORD_PATH=self.path)
        self.org = self.build()

    def write(self, facts):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"facts": facts}, f)

    def build(self):
        self.tg = FakeSender()
        org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        org.deliver()
        return org

    def say(self, text, who="100"):
        reply = self.org.dispatcher.handle(InboundMessage("telegram", who, text=text))
        self.org.deliver()
        return reply or ""

    def confirm(self):
        self.say("track record")
        return self.say("confirm track record")

    def lane(self, kind, answer):
        job = self.org.lane.claim_next(lambda j: j.kind == kind)
        self.assertIsNotNone(job, kind)
        self.org.lane.complete(job.id, answer)
        self.org.deliver()
        return job


class TestLoading(Base):
    def test_nothing_is_used_until_the_founder_confirms(self):
        self.assertIn("7 fact(s)", self.tg.sent[0][1])
        self.assertIn("held back 3", self.tg.sent[0][1])
        self.assertEqual({f.status for f in self.org.track_record.rows()}, {Status.SOURCED})
        self.assertNotIn("Kite Fair", pitch_context(self.org))
        self.assertIn("full list first", self.say("confirm track record"))        # can't confirm it unseen
        self.assertEqual(self.org.track_record.confirmed(), [])
        self.assertIn("Confirmed 7", self.say("confirm track record"))
        self.assertIn("Kite Fair", pitch_context(self.org))

    def test_flagged_and_confidential_never_enter_the_ledger(self):
        self.confirm()
        everything = " ".join(str(f.value) for f in self.org.facts.all()) + pitch_context(self.org) + " ".join(
            t for _, t, _ in self.tg.sent)
        for s in SECRETS:
            self.assertNotIn(s, everything)

    def test_team_only_facts_stay_out_of_public_text(self):
        self.confirm()
        ctx = pitch_context(self.org)
        self.assertNotIn("Sample Traders", ctx)
        self.assertNotIn("Sample Hall", ctx)
        self.assertIn("about 340", ctx)
        self.assertIn("Sample Hall", org_status(self.org, "dhruva", "where was the kite fair?"))
        self.assertNotIn("Sample Hall", org_status(self.org, "ravi", "where was the kite fair?"))      # a volunteer

    def test_past_counts_do_not_mix_with_sessions(self):
        self.confirm()
        self.assertIn("students reached (sum of confirmed counts): 0", org_context(self.org))
        self.assertNotIn("Kite Fair", org_context(self.org))                 # captions about today don't get it
        self.org.brief_data("dhruva", datetime.now(timezone.utc))

    def test_only_the_founder(self):
        self.assertIn("Only the founder", self.say("confirm track record", who="200"))
        self.assertIn("Only the founder", self.say("drop from track record: 1", who="200"))
        record = TrackRecord(FactStore())
        record.load(self.path)
        count = next(f for f in record.rows() if f.kind == "past_participant_count")
        with self.assertRaises(VerificationError):
            record.facts.verify(count.id, by="ai:x", human=False)

    def test_drop_survives_a_restart_and_numbers_hold(self):
        self.say("track record")
        listing = self.tg.sent[-1][1] if "Kite" in self.tg.sent[-1][1] else self.tg.sent[-2][1]
        self.assertIn("1. Kite Fair", listing)
        self.assertIn("Sample Hall*", listing)
        self.assertIn("took part: about 340", self.say("drop from track record: 1b"))
        self.assertIn("Lantern Lab", self.say("drop from track record: 2"))
        self.assertIn("couldn't find", self.say("drop from track record: 2"))
        self.org.save_state()
        self.org = self.build()
        self.assertEqual(self.tg.sent, [])                                    # nothing new, so no message
        self.confirm()
        ctx = pitch_context(self.org)
        self.assertIn("Kite Fair", ctx)
        self.assertNotIn("340", ctx)
        self.assertNotIn("Lantern", ctx)
        self.assertEqual([g.number for g in self.org.track_record.groups()], [1, 3, 4])

    def test_a_corrected_file_replaces_the_old_fact_and_asks_again(self):
        self.confirm()
        fixed = [dict(f, value=310) if f["value"] == 340 else f for f in FACTS]
        self.write(fixed)
        self.org = self.build()
        self.assertNotIn("340", pitch_context(self.org))
        self.assertNotIn("310", pitch_context(self.org))                      # new value: waits for the founder
        self.confirm()
        self.assertIn("310", pitch_context(self.org))
        self.write(FACTS)                                                      # and back again
        self.org = self.build()
        self.confirm()
        self.assertIn("340", pitch_context(self.org))

    def test_a_bad_file_changes_nothing_and_leaks_nothing(self):
        self.confirm()
        for bad in ("not json $98,765", json.dumps({"facts": []}), json.dumps({"facts": [{"subject": "org:x"}]})):
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(bad)
            with self.assertRaises(TrackRecordError):
                read(self.path)
            self.org = self.build()
            self.assertIn("couldn't load", self.tg.sent[0][1])
            self.assertNotIn("98,765", self.tg.sent[0][1])
            self.assertIn("Kite Fair", pitch_context(self.org))

    def test_a_long_list_arrives_whole(self):
        many = [fact(f"activity:fair-{i}", "title", f"Fair number {i} " + "x" * 90) for i in range(60)]
        self.write(FACTS + many)
        self.org = self.build()
        before = len(self.tg.sent)
        self.say("track record")
        pages = [t for _, t, _ in self.tg.sent[before:]]
        self.assertTrue(all(len(p) <= 4096 for p in pages))
        self.assertIn("Fair number 59", "".join(pages))


class TestUse(Base):
    def setUp(self):
        super().setUp()
        self.confirm()

    def test_a_number_must_match_the_activity_it_is_said_about(self):
        cite = self.org.track_record.cite
        self.assertTrue(cite("About 340 students came to our Kite Fair last year.", set())[0])
        self.assertTrue(cite("Together we have reached 2,750 students and neighbours.", set())[0])
        self.assertFalse(cite("About 75 students came to our Kite Fair.", set())[0])
        self.assertFalse(cite("Today 340 students built rockets.", set())[0])
        self.assertFalse(cite("We planted 4321 trees.", set())[0])
        self.assertTrue(cite("Today 26 students built rockets in 2026.", {26})[0])
        ok, claims = cite("The Kite Fair drew about 340 people.", set())
        self.assertEqual([self.org.facts.get(i).value for i in claims], [340])

    def test_pitches_and_applications_get_it(self):
        self.say("campaign: Hello | csr | 3 calls")
        self.assertIn("Kite Fair", self.org.lane.claim_next(lambda j: j.kind == "outreach.campaign").context)
        self.org.critic.request()
        self.assertIn("Kite Fair", self.org.lane.claim_next(lambda j: j.kind == "critic.review").context)

    def test_look_back_story_through_approval(self):
        self.assertIn("Which past activity", self.say("blog: balloon day"))
        self.assertIn("look back at Kite Fair", self.say("blog: kite fair"))
        job = self.lane("pr.story", "TITLE: Looking back at the Kite Fair\nBLOG:\nAbout 340 students flew kites at "
                                    "the Kite Fair.\nPRESS NOTE:\nThe Kite Fair drew about 340 students.")
        self.assertIn("took part: about 340", job.context)
        self.assertNotIn("Sample Hall", job.context)
        self.assertIn("look back", job.instructions)
        story = self.org.pr.stories["history:activity:kite-fair"]
        self.assertEqual(story.status, "pending", self.org.pr.errors)
        self.assertEqual(len(self.org.desk.requests[story.request_id].action.fact_claims), 1)
        self.assertIn("already a story", self.say("blog: kite fair"))

    def test_story_with_another_activitys_number_is_refused(self):
        self.say("blog: kite fair")
        self.lane("pr.story", "TITLE: Kites\nBLOG:\nAbout 75 students came to the Kite Fair.\nPRESS NOTE:\nA fair.")
        self.assertEqual(self.org.pr.stories["history:activity:kite-fair"].status, "unusable")

    def test_dropping_a_fact_blocks_a_draft_that_uses_it(self):
        self.say("blog: kite fair")
        self.lane("pr.story", "TITLE: Kites\nBLOG:\nThe Kite Fair drew about 340 people.\nPRESS NOTE:\nA fair.")
        story = self.org.pr.stories["history:activity:kite-fair"]
        self.say("drop from track record: 1b")
        self.org.dispatcher.handle(InboundMessage("telegram", "100", button_reply=f"approve:{story.request_id}"))
        self.assertNotEqual(self.org.desk.requests[story.request_id].status.value, "approved")


if __name__ == "__main__":
    unittest.main()
