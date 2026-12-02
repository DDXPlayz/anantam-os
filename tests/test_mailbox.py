"""D13: each department sends from its own mailbox, and the mailbox is sorted the way the founder asked."""
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from app.channels.email import MailboxPool, OutboundEmail
from app.departments.mailbox import sort_mailbox
from app.departments.outreach import Stage
from tests.test_growth import Base

TODAY = date(2026, 12, 3)


class FakeBox:
    def __init__(self, user):
        self.user, self.configured, self.sent = user, True, []

    def send(self, out, prefer=None, department=None):
        self.sent.append(out.to)
        return f"<{len(self.sent)}@{self.user}>"


def pool(owners):
    boxes = [FakeBox(a) for a in ("shared@x.org", "sponsor@x.org", "grants@x.org")]
    p = MailboxPool(boxes, [], lambda first, today: 2)
    p.owners = owners
    return p, {b.user: b for b in boxes}


class Pool(unittest.TestCase):
    def test_department_uses_its_own_then_shared_never_another(self):
        p, boxes = pool({"sponsor@x.org": "sponsorship", "grants@x.org": "grants"})
        for i in range(4):
            p.send(OutboundEmail(f"a{i}@csr.org", "s", "b"), department="sponsorship")
        self.assertEqual(len(boxes["sponsor@x.org"].sent), 2)
        self.assertEqual(len(boxes["shared@x.org"].sent), 2)
        self.assertEqual(boxes["grants@x.org"].sent, [])
        with self.assertRaises(Exception):
            p.send(OutboundEmail("a5@csr.org", "s", "b"), department="sponsorship")

    def test_unknown_department_uses_shared_only(self):
        p, boxes = pool({"sponsor@x.org": "sponsorship", "grants@x.org": "grants"})
        p.send(OutboundEmail("x@y.org", "s", "b"), department="pr")
        self.assertEqual(len(boxes["shared@x.org"].sent), 1)

    def test_follow_up_stays_in_thread(self):
        p, boxes = pool({"sponsor@x.org": "sponsorship"})
        p.send(OutboundEmail("x@y.org", "s", "b"), prefer="sponsor@x.org", department="grants")
        self.assertEqual(boxes["sponsor@x.org"].sent, ["x@y.org"])


class Config(Base):
    def test_secret_file_format(self):
        self.env["OUTREACH_MAILBOXES"] = "sponsorship=sponsor@x.org:pa=ss,shared2@x.org:pw2"
        org = self.build()
        smtp = org.outreach.smtp
        self.assertIsInstance(smtp, MailboxPool)
        self.assertEqual(smtp.owners, {"sponsor@x.org": "sponsorship"})
        self.assertEqual([s.user for s in smtp.senders][1:], ["sponsor@x.org", "shared2@x.org"])
        self.assertEqual(smtp.senders[1].password, "pa=ss")


def lead(org, stage, kind="csr", touches=(), next_on=None):
    return SimpleNamespace(org=org, email=f"{org}@x.org", kind=kind, stage=Stage(stage), touches=list(touches),
                           next_on=next_on, owner=None)


class Sorting(unittest.TestCase):
    def test_sections(self):
        reply = {"on": "2026-12-02", "kind": "reply", "note": "Interested, call us"}
        closed = {"on": "2026-12-01", "kind": "closed", "note": "no reply"}
        leads = [lead("Keen", "replied", touches=[reply]),
                 lead("School", "with_human", kind="school", touches=[reply]),
                 lead("Due", "contacted", next_on=TODAY),
                 lead("Later", "contacted", next_on=TODAY + timedelta(days=5)),
                 lead("Quiet", "lost", touches=[closed]),
                 lead("Nope", "opted_out", touches=[reply]),
                 lead("Gone", "bad_email")]
        dept = {"csr": "sponsorship", "school": "partnerships"}
        v = sort_mailbox(leads, TODAY, lambda ld: dept.get(ld.kind))
        names = {k: [r["org"] for r in rows] for k, rows in v.sections.items()}
        self.assertEqual(names["possible"], ["School", "Keen"])          # sorted by department
        self.assertEqual(sorted(names["follow_up"]), ["Due", "School"])
        self.assertEqual(sorted(names["replied"]), ["Keen", "Nope", "School"])
        self.assertEqual(names["ignored"], ["Quiet"])
        self.assertEqual(names["bounced"], ["Gone"])
        self.assertEqual(v.waiting, 1)
        only = sort_mailbox(leads, TODAY, lambda ld: dept.get(ld.kind), "partnerships")
        self.assertEqual([r["org"] for r in only.sections["possible"]], ["School"])


class Chat(Base):
    def test_mailbox_command_and_dashboard(self):
        self.say(100, "lead: Acme Foundation | csr@acme.example.org | csr | Funds STEM labs in Delhi schools | Priya")
        reply = self.say(100, "mailbox")
        self.assertIn("Mailbox: 0 possible leads", reply)
        self.assertIn("Mailbox (sponsorship)", self.say(100, "mailbox sponsorship"))
        self.assertIn("only for the founder", self.say(300, "mailbox"))   # volunteers don't see the mailbox
        from app.dashboard import views
        state = SimpleNamespace(dispatcher=self.org.dispatcher, org=self.org, kill_switches=set())
        page = views.render(views.snapshot(state, "dhruva"), "Anantam", "A.R.T.H.U.R.")
        self.assertIn("Possible leads", page)
        self.assertIn("Bounced", page)


if __name__ == "__main__":
    unittest.main()
