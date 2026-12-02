"""Durability: state survives a restart, and the ledgers cannot be edited in the database."""
import os
import sqlite3
import tempfile
import unittest

from app.config import Settings
from app.core.facts import Fact, Status
from app.core.journal import Journal
from app.workflows.approvals import ApprovalStatus
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


class TestJournal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "aos.db")

    def org(self, sender=None):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=self.path)
        return build_org(Settings(), env=env, senders={"telegram": sender or FakeSender()})

    def test_survives_restart(self):
        from app.channels.model import InboundMessage
        org1 = self.org()
        org1.dispatcher.handle(InboundMessage("telegram", "100", text="session done, 25 students"))
        org1.dispatcher.handle(InboundMessage("telegram", "100", text="yes"))
        org1.deliver()
        req = org1.desk.pending()[0]
        org1.journal.db.close()

        org2 = self.org()                          # "restart"
        count = [f for f in org2.facts.all() if f.kind == "participant_count" and org2.facts.is_current(f.id)][0]
        self.assertEqual((count.value, count.status), (25, Status.VERIFIED))
        self.assertEqual(len(org2.dispatcher.activities), 1)
        restored = org2.desk.requests[req.id]
        self.assertEqual(restored.status, ApprovalStatus.PENDING)
        # The approval still works after the restart, gate included.
        reply = org2.desk.handle_button("asha", f"approve:{req.id}")
        self.assertIn("Approved", reply)
        self.assertTrue(any(e.type == "activity.confirmed" for e in org2.events.all()))
        self.assertTrue(org2.audit.entries())

    def test_ledgers_are_append_only_in_the_database(self):
        j = Journal(self.path)
        j.put_fact(Fact(subject="s", kind="k", value=1, source="x", writer="w"))
        from app.core.events import AuditEntry, Event
        j.put_audit(AuditEntry("a", "b", "c", "d"))
        j.put_event(Event(type="t", source="s"))
        for sql in ("UPDATE facts SET body = '{}'", "DELETE FROM facts",
                    "DELETE FROM audit", "UPDATE events SET type='x'"):
            with self.assertRaises(sqlite3.DatabaseError):
                j.db.execute(sql)

    def test_storage_failure_leaves_memory_unchanged(self):
        org = self.org()
        org.journal.db.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            org.facts.add(Fact(subject="s", kind="k", value=1, source="x", writer="w"))
        self.assertEqual(org.facts.all(), [])

    def test_backup(self):
        org = self.org()
        org.facts.add(Fact(subject="s", kind="k", value=1, source="x", writer="w"))
        dest = os.path.join(self.dir, "backup.db")
        org.journal.backup_to(dest)
        self.assertEqual(len(Journal(dest).facts()), 1)


if __name__ == "__main__":
    unittest.main()
