"""Erasure (ADR-0027): a guardian's withdrawal is honoured, the ledgers stay append-only for everything else."""
import json
import os
import sqlite3
import tempfile
import unittest

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.events import AuditEntry, Event
from app.core.facts import Fact, Sensitivity
from app.core.journal import Journal
from app.identity.assurance import NeedsConfirm, weak
from app.wiring import build_org
from app.wiring_erasure import Erasure, clean, pattern
from tests.test_e2e_loop import ENV, FakeSender

CHILD = "Riya Sharma"


def old_database(path):
    """A database made before erasures existed: the plain refuse-everything triggers."""
    db = sqlite3.connect(path, isolation_level=None)
    db.executescript("""
        CREATE TABLE facts  (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, body TEXT NOT NULL);
        CREATE TABLE audit  (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL);
        CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, type TEXT, body TEXT NOT NULL);
        CREATE TABLE records (kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (kind, id));""")
    for t in ("facts", "audit", "events"):
        for op in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER {t}_no_{op.lower()} BEFORE {op} ON {t} "
                       f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
    db.close()


class LedgerErasure(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "aos.db")

    def test_an_existing_database_gets_the_new_guard_and_keeps_its_rows(self):
        old_database(self.path)
        j = Journal(self.path)
        j.put_fact(Fact(subject="activity:1", kind="note", value=f"{CHILD} was brilliant", source="x", writer="d",
                        sensitivity=Sensitivity.PARTICIPANT))
        j.put_fact(Fact(subject="activity:1", kind="note", value="the room was cold", source="x", writer="d"))
        j.put_audit(AuditEntry("dhruva", "note", "x", "ok", f"about {CHILD}"))
        j.put_event(Event(type="note.added", source="t", payload={"text": f"{CHILD.upper()} came"}))
        j.put_record("approval", "r1", {"draft": f"Well done {CHILD}!", "status": "pending"})
        for sql in ("UPDATE facts SET body = '{}'", "DELETE FROM facts", "UPDATE facts SET body = "
                    "'{\"erased\": \"er-x\"}'", "UPDATE events SET type = 'x'", "DELETE FROM audit"):
            with self.assertRaises(sqlite3.DatabaseError, msg=sql):
                j.db.execute(sql)                                    # no recorded erasure: still refused
        pat = pattern(CHILD)
        counts = j.erase("er-1", {"id": "er-1", "by": "dhruva", "why": "guardian withdrew"},
                         lambda b: bool(pat.search(b)), lambda d: clean(d, pat))
        self.assertEqual(counts, {"facts": 1, "audit": 1, "events": 1, "records": 1})
        j.db.close()

        again = Journal(self.path)                                   # reopened: the erasure holds
        self.assertEqual([f.value for f in again.facts()], ["the room was cold"])
        self.assertEqual((again.audit(), again.events()), ([], []))
        self.assertEqual(again.records("approval")[0]["draft"], "Well done [erased]!")
        self.assertEqual([e["id"] for e in again.erasures()], ["er-1"])
        self.assertNotIn("Riya", json.dumps(again.erasures(), default=str))
        self.assertEqual(again.still_mentioning(lambda b: bool(pat.search(b))), [])
        with self.assertRaises(sqlite3.DatabaseError):               # a tombstone can't be changed or removed
            again.db.execute("UPDATE facts SET body = '{\"erased\": \"er-2\"}' WHERE seq = 1")
        with self.assertRaises(sqlite3.DatabaseError):
            again.db.execute("DELETE FROM facts WHERE seq = 1")
        with self.assertRaises(sqlite3.DatabaseError):               # nor the record that the erasure happened
            again.db.execute("DELETE FROM erasures")
        with self.assertRaises(sqlite3.DatabaseError):
            again.db.execute("UPDATE erased_rows SET erasure = 'x'")

    def test_names_match_whole_words_only_and_never_rewrite_enums(self):
        pat = pattern("Riya")
        from collections import deque
        turns = deque(["Riya said hi"], maxlen=4)
        self.assertEqual(list(clean(turns, pat)), ["[erased] said hi"])
        self.assertEqual(clean({"a": ["Riya came", "Priya came"], "b": ("riya",)}, pat),
                         {"a": ["[erased] came", "Priya came"], "b": ("[erased]",)})
        from app.workflows.approvals import ApprovalStatus
        self.assertIs(clean([ApprovalStatus.PENDING], pat)[0], ApprovalStatus.PENDING)
        self.assertIsNone(pattern("ab"))
        self.assertIsNone(pattern("students"))


class ChatErasure(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "aos.db")
        self.env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=self.path)
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=self.env, senders={"telegram": self.tg})
        self.say(f"session done, 20 students. {CHILD} built the fastest car")
        self.say("yes")

    def say(self, text, chat="100"):
        reply = self.org.dispatcher.handle(InboundMessage("telegram", chat, text=text))
        self.org.deliver()
        return reply

    def mentions(self, org):
        pat = pattern(CHILD)
        return [f for f in org.facts.all() if pat.search(json.dumps(f.value))]

    def code(self, reply):
        return reply.rsplit("reply: erase ", 1)[1].split(".")[0]

    def test_only_the_founder_and_only_with_the_code(self):
        self.assertTrue(self.mentions(self.org))
        self.assertIn("Only the founder", self.say(f"erase participant: {CHILD}", chat="200"))
        reply = self.say(f"erase participant: {CHILD} | guardian withdrew")
        self.assertIn("can't be undone", reply)
        self.assertIn("Cancelled", self.say("yes"))                   # a plain yes isn't enough
        self.assertTrue(self.mentions(self.org))

    def test_a_team_members_name_is_refused(self):
        self.assertIn("someone on the team", self.say("erase participant: Asha"))

    def test_after_a_face_sign_in_it_needs_a_passkey(self):
        token = weak.set(True)
        try:
            with self.assertRaises(NeedsConfirm):
                self.org.dispatcher.handle(InboundMessage("telegram", "100", text=f"erase participant: {CHILD}"))
        finally:
            weak.reset(token)

    def test_erasure_reaches_memory_the_database_and_a_restart(self):
        request = self.say(f"erase participant: {CHILD} | {CHILD}'s guardian withdrew")
        reply = self.say(f"erase {self.code(request)}")
        self.assertIn("Erased:", reply)
        self.assertNotIn("Still found", reply)
        self.assertEqual(self.mentions(self.org), [])
        self.assertFalse(any(pattern(CHILD).search(json.dumps(e.payload)) for e in self.org.events.all()))
        self.assertTrue(any(a.action == "participant.erased" for a in self.org.audit.entries()))
        self.assertTrue(self.org.facts.all())                         # everything else is still there
        self.org.journal.db.close()

        org2 = build_org(Settings(), env=self.env, senders={"telegram": FakeSender()})
        self.assertEqual(self.mentions(org2), [])
        self.assertEqual(org2.journal.still_mentioning(lambda b: bool(pattern(CHILD).search(b))), [])
        record = org2.journal.erasures()[0]
        self.assertEqual((record["by"], record["what"]), ("dhruva", "participant"))
        self.assertEqual(record["why"], "[participant]'s guardian withdrew")
        self.assertTrue(any(a.action == "participant.erased" for a in org2.audit.entries()))

    def test_photos_tagged_with_them_and_their_consent_links_go(self):
        st = self.org.studio
        lib = st.lib
        folder = lib.root / "2026" / "robotics"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "a.jpg").write_bytes(b"jpeg")
        pid = lib.add(sha="s1", name="a.jpg", path="2026/robotics/a.jpg")
        lib.update(pid, status="kept", people=[CHILD, "Arjun"])
        other = lib.add(sha="s2", name="b.jpg", path="2026/robotics/b.jpg")
        lib.update(other, status="kept", people=["Arjun"])
        f = self.org.facts.add(Fact(subject=f"activity:photo-{pid}", kind="consent", value={"scopes": ["social"]},
                                    source="studio:dhruva", writer="dhruva", sensitivity=Sensitivity.PARTICIPANT))
        self.org.facts.verify(f.id, by="dhruva", human=True)
        self.org.apply_consents()
        self.assertIn(f"class:photo-{pid}", self.org.gate.consents)
        e = Erasure(self.org, CHILD, "withdrawn")
        self.assertEqual(e.preview()["photos"], 1)
        got = e.run("dhruva")
        self.assertEqual(got["photos"], 1)
        self.assertIsNone(lib.photo(pid))
        self.assertFalse((folder / "a.jpg").exists())
        self.assertIsNotNone(lib.photo(other))                        # untagged photos stay
        self.assertNotIn(f"class:photo-{pid}", self.org.gate.consents)
        self.assertFalse([x for x in self.org.facts.all() if x.subject == f"activity:photo-{pid}"])


if __name__ == "__main__":
    unittest.main()
