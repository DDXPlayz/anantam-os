"""Weekly content plan: empty days only, grounded numbers, archive photos, publish at the planned time."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from app.channels.model import InboundMessage
from app.config import Settings
from app.departments.planner import parse_plan
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender, jpeg

NOW = datetime(2026, 12, 2, 6, tzinfo=timezone.utc)        # a Wednesday; next week starts Mon 7 Dec

PLAN = """DAY: MON
TYPE: behind-the-scenes
POST:
How a balsa racer goes from sketch to track in one afternoon. #STEMForAll #Anantam
---
DAY: TUE
TYPE: throwback
POST:
Throwback to the day 30 students raced their first cars. #Throwback #Anantam
---
DAY: WED
TYPE: curiosity
POST:
Why do racing cars have wings? 99 out of 100 people guess wrong. #STEM
---"""


def build():
    files = {f"f{i}": jpeg(80 + i) for i in range(3)}
    tg = PhotoSender(files)
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
    org = build_org(Settings(), env=env, senders={"telegram": tg})
    with mock.patch("app.media.store.detect_faces", return_value=[]):
        for fid, data in files.items():
            org.media.add(data, "image", activity="activity:archive", source=fid)
    d = org.dispatcher
    d.handle(InboundMessage("telegram", "100", text="session done, 30 students"))
    d.handle(InboundMessage("telegram", "100", text="yes"))
    for r in list(org.desk.pending()):
        org.desk.handle_button("dhruva", f"reject:{r.id}")
    d.handle(InboundMessage("telegram", "100", text="workshop at the community centre on 10/12",
                            received_at=NOW))
    d.handle(InboundMessage("telegram", "100", text="yes", received_at=NOW))
    return org, tg, env


class TestPlanner(unittest.TestCase):
    def test_plan_skips_session_days_and_ungrounded_posts(self):
        org, tg, _ = build()
        job = org.planner.weekly(NOW)
        self.assertNotIn("THU", job.instructions.split("days next week:")[1].split(".")[0])   # 10 Dec is busy
        org.lane.claim_next()
        org.lane.complete(job.id, PLAN)
        planned = [r for r in org.desk.pending() if r.draft.startswith("Planned for")]
        self.assertEqual(len(planned), 2)                          # the "99 out of 100" post is dropped
        self.assertIn("ungrounded", org.planner.rejected[0])
        self.assertTrue(planned[0].draft.startswith("Planned for Mon 07 Dec, 18:30"))
        self.assertEqual(len({r.media[0] for r in planned}), 2)    # different archive photos

    def test_approved_post_waits_for_its_slot(self):
        org, tg, _ = build()
        job = org.planner.weekly(NOW)
        org.lane.claim_next()
        org.lane.complete(job.id, PLAN)
        monday = [r for r in org.desk.pending() if "Mon 07 Dec" in r.draft][0]
        with mock.patch("app.departments.publisher.datetime", wraps=datetime) as clock:      # approved on 2 Dec
            clock.now.return_value = NOW
            org.desk.handle_button("asha", f"facesok:{monday.id}")
        self.assertNotIn(monday.id, org.publisher.published)       # not yet
        self.assertEqual(org.publish_planned(datetime(2026, 12, 7, 12, tzinfo=timezone.utc)), 0)  # 17:30 IST
        self.assertEqual(org.publish_planned(datetime(2026, 12, 7, 13, 5, tzinfo=timezone.utc)), 1)
        self.assertEqual(org.publisher.published[monday.id], "manual")
        h = [h for h in org.handoffs.active() if h.source == f"post:{monday.id}"][0]
        self.assertNotIn("Planned for", h.copy[0][1])               # just the caption

    def test_late_approval_publishes_at_once(self):
        org, tg, env = build()
        job = org.planner.weekly(NOW)
        org.lane.claim_next()
        org.lane.complete(job.id, PLAN)
        monday = [r for r in org.desk.pending() if "Mon 07 Dec" in r.draft][0]
        org.planner.schedule[monday.id] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        org.desk.handle_button("asha", f"facesok:{monday.id}")
        self.assertIn(monday.id, org.publisher.published)
        org.save_state()
        org2 = build_org(Settings(), env=env, senders={"telegram": PhotoSender({})})
        self.assertEqual(set(org2.planner.schedule), set(org.planner.schedule))

    def test_parse(self):
        posts = parse_plan(PLAN, date(2026, 12, 7))
        self.assertEqual([p.day.day for p in posts], [7, 8, 9])
        self.assertEqual(posts[1].kind, "throwback")


if __name__ == "__main__":
    unittest.main()
