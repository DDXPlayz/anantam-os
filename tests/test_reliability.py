"""Faults that used to lose a message, stop the bot or misread a reply (ADR-0021)."""
import json
import os
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timezone
from unittest import mock

import httpx

from app.api.main import AppState, Secrets
from app.channels.email import OPT_OUT_LINE, EmailError, MailboxPool, parse_email
from app.channels.model import InboundMessage
from app.channels.senders import MESSAGE_MAX, Button, SendError, TelegramSender, WhatsAppSender, split_text
from app.channels.telegram_poll import TelegramPoller
from app.config import Settings
from app.core.events import Event
from app.core.facts import Sensitivity
from app.departments.outreach import OPT_OUT
from app.router.policy import INTERACTIVE_TIMEOUT, CallResult, Priority, Router, default_routes
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender


def update(n, text="hi"):
    return {"update_id": n, "message": {"message_id": n, "from": {"id": 5}, "text": text}}


def mock_http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


class Org(unittest.TestCase):
    def setUp(self):
        self.env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        self.tg = FakeSender()
        self.org = self.build(self.tg)

    def build(self, sender=None):
        return build_org(Settings(), env=self.env, senders={"telegram": sender or FakeSender()})

    @staticmethod
    def say(org, text, **kw):
        return org.dispatcher.handle(InboundMessage("telegram", "100", text=text, **kw))


class Polling(unittest.TestCase):
    def test_one_bad_message_does_not_stop_the_next(self):
        got = []

        def handle(msg):
            got.append(msg.text)
            if msg.text == "bad":
                raise KeyError("bug")
        p = TelegramPoller("t", handle, client=mock_http(
            lambda r: httpx.Response(200, json={"result": [update(1, "bad"), update(2, "good")]})))
        self.assertEqual(p.poll_once(0), 2)
        self.assertEqual(got, ["bad", "good"])
        self.assertEqual(len(p.handler_errors), 1)
        self.assertEqual(p.offset, 3)

    def test_no_network_at_start_then_recovers(self):
        up = []

        def handler(request):
            if not up:
                raise httpx.ConnectError("down")
            return httpx.Response(200, json={"ok": True, "result": []})
        p = TelegramPoller("t", lambda m: None, client=mock_http(handler))
        self.assertFalse(p.start())
        self.assertGreater(p.pause_seconds, 0)
        for _ in range(12):
            p.poll_once(0)
        self.assertEqual(p.pause_seconds, 60)               # backs off, but never for longer than a minute
        up.append(1)
        self.assertTrue(p.start())
        self.assertEqual(p.pause_seconds, 0)

    def test_page_instead_of_json(self):
        p = TelegramPoller("t", lambda m: None, client=mock_http(lambda r: httpx.Response(200, text="<html>")))
        self.assertEqual(p.poll_once(0), 0)
        self.assertEqual(p.errors, 1)


class Inbound(Org):
    def state(self):
        return AppState(Secrets(None, None, None), self.org.dispatcher, outbox=self.org.outbox, org=self.org)

    def test_same_message_delivered_twice_is_handled_once(self):
        state = self.state()
        for _ in range(2):
            state.process(InboundMessage("telegram", "100", text="remind me to call Priya tomorrow", message_id="9"))
        self.assertEqual(len(self.org.personal_reminders), 1)

    def test_fault_in_our_code_is_said_and_recorded(self):
        state = self.state()
        with mock.patch.object(self.org.dispatcher, "handle", side_effect=RuntimeError("boom")):
            state.process(InboundMessage("telegram", "100", text="hello", message_id="1"))
        self.assertTrue(self.tg.sent)                                   # not silence
        self.assertNotIn("boom", self.tg.sent[-1][1])
        self.assertTrue(any("boom" in str(e) for e in self.org.scheduler.errors))

    def test_edited_message_does_not_act_twice(self):
        self.say(self.org, "remind me to call Priya tomorrow")
        self.assertIn("edited", self.say(self.org, "remind me to call Priya today at 11pm", edited=True))
        self.assertEqual(len(self.org.personal_reminders), 1)

    def test_yes_still_counts_after_a_restart(self):
        self.say(self.org, "session done, 40 kids, built bridges")
        self.org.save_state()
        self.say(again := self.build(), "yes")
        counts = [f for f in again.facts.all()
                  if f.kind == "participant_count" and again.facts.is_current(f.id)]
        self.assertEqual([(f.value, f.status.value) for f in counts], [(40, "verified")])


class Delivery(Org):
    def test_missing_photo_does_not_lose_the_queue(self):
        self.org.outbox.send("telegram", "100", "with photo", media=["/nope/gone.jpg"])
        self.org.outbox.send("telegram", "100", "second")
        self.org.deliver()
        texts = [t for _, t, _ in self.tg.sent]
        self.assertIn("no longer on the computer", texts[0])
        self.assertEqual(texts[1], "second")
        self.assertFalse(self.org.outbox.messages)

    def test_refused_for_good_is_shown_on_screen_not_retried(self):
        class Blocked(FakeSender):
            def send(self, *a, **k):
                raise SendError("blocked by the user", permanent=True)
        org = self.build(Blocked())
        org.outbox.send("telegram", "100", "important")
        org.deliver()
        self.assertFalse(org.outbox.messages)
        self.assertIn("important", str(org.notices.items))

    def test_no_connection_keeps_everything_and_asks_once(self):
        tries = []

        class Down(FakeSender):
            def send(self, *a, **k):
                tries.append(a)
                try:
                    raise httpx.ConnectError("down")
                except httpx.ConnectError as exc:
                    raise SendError("no network") from exc
        org = self.build(Down())
        for n in range(5):
            org.outbox.send("telegram", "100", str(n))
        org.deliver()
        self.assertEqual(len(tries), 1)
        self.assertEqual([m.text for m in org.outbox.messages], list("01234"))

    def test_failing_listener_does_not_stop_the_others(self):
        got = []

        def broken(event):
            raise ValueError("listener")
        self.org.events.subscribe("probe.event", broken)
        self.org.events.subscribe("probe.event", got.append)
        self.org.events.publish(Event(type="probe.event", source="test"))
        self.assertEqual(len(got), 1)
        self.assertTrue(any("listener" in str(e) for e in self.org.scheduler.errors))

    def test_records_written_together_are_all_or_nothing(self):
        journal = self.org.journal
        with self.assertRaises(ValueError), journal.together():
            journal.put_record("probe", "1", {"a": 1})
            raise ValueError
        self.assertEqual(list(journal.records("probe")), [])
        with journal.together():
            journal.put_record("probe", "1", {"a": 2})
        self.assertEqual(list(journal.records("probe")), [{"a": 2}])


class LongMessages(unittest.TestCase):
    TEXT = "\n\n".join(f"Paragraph {n} " + "word " * 60 for n in range(40))

    def test_split_drops_nothing(self):
        parts = split_text(self.TEXT)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= MESSAGE_MAX for p in parts))
        self.assertEqual(" ".join(parts).split(), self.TEXT.split())

    def test_telegram_buttons_come_with_the_last_part(self):
        sent = []

        def handler(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        TelegramSender("t", client=mock_http(handler)).send("1", self.TEXT, [Button("approve:1", "Approve")])
        self.assertEqual([("reply_markup" in b) for b in sent], [False] * (len(sent) - 1) + [True])

    def test_whatsapp_long_card_is_readable_before_its_buttons(self):
        sent = []

        def handler(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"messages": [{"id": "1"}]})
        WhatsAppSender("t", "1", client=mock_http(handler)).send("91", "x " * 900, [Button("approve:1", "Approve")])
        self.assertEqual([b["type"] for b in sent], ["text", "interactive"])
        self.assertLessEqual(len(sent[-1]["interactive"]["body"]["text"]), 1024)

    def test_telegram_block_is_permanent(self):
        s = TelegramSender("t", client=mock_http(lambda r: httpx.Response(403, json={"description": "blocked"})))
        with self.assertRaises(SendError) as caught:
            s.send("1", "hi")
        self.assertTrue(caught.exception.permanent)


HEAD = "From: P <p@x.org>\nSubject: Re: hi\nMessage-ID: <1@x>\n"


class ReadingEmail(unittest.TestCase):
    def test_outlook_reply_is_not_an_opt_out(self):
        m = parse_email((HEAD + "Content-Type: text/plain\n\nYes please, tell me more.\n\n-----Original Message-----\n"
                         "From: Us\nSent: Monday\n\nHello\n\n" + OPT_OUT_LINE).encode())
        self.assertIn("tell me more", m.body)
        self.assertIsNone(OPT_OUT.search(m.body))

    def test_gmail_heading_over_two_lines(self):
        m = parse_email((HEAD + "Content-Type: text/plain\n\nSounds good.\n\nOn Mon, 7 Dec 2026 at 10:00, The Team\n"
                         "<us@example.org> wrote:\n> Hello\n> " + OPT_OUT_LINE).encode())
        self.assertEqual(m.body.strip(), "Sounds good.")

    def test_html_only_reply_is_read(self):
        m = parse_email((HEAD + "Content-Type: text/html\n\n<style>p{}</style><p>Yes, <b>call</b> me</p>").encode())
        self.assertEqual(" ".join(m.body.split()), "Yes, call me")

    def test_one_mailbox_down_keeps_the_mail_from_the_other(self):
        class Reader:
            def __init__(self, user, mail):
                self.user, self.mail, self.configured = user, mail, True

            def fetch_unseen(self, limit=50):
                if self.mail is None:
                    raise EmailError("login failed")
                return self.mail
        pool = MailboxPool([], [Reader("a", ["mail"]), Reader("b", None)], lambda *a: 1)
        self.assertEqual(pool.fetch_unseen(), ["mail"])
        self.assertIn("login failed", pool.read_errors[0])
        with self.assertRaises(EmailError):
            MailboxPool([], [Reader("b", None)], lambda *a: 1).fetch_unseen()


class OptOut(Org):
    def test_colleague_opting_out_blocks_both_addresses(self):
        o = self.org.outreach
        lead = o.add_lead("Acme", "csr@acme.example.org", "csr", "funds STEM", "test")
        lead = lead if hasattr(lead, "touches") else o.by_email("csr@acme.example.org")
        lead.touches.append({"on": "2026-12-01", "kind": "email", "message_id": "<ours@x>"})
        m = parse_email(b"From: Ravi <Ravi@acme.example.org>\nSubject: Re: hi\nMessage-ID: <2@x>\n"
                        b"In-Reply-To: <ours@x>\nContent-Type: text/plain\n\nNo thanks, please remove me.")
        o._read_one(m, datetime.now(timezone.utc), Counter(), [])
        self.assertLessEqual({"csr@acme.example.org", "ravi@acme.example.org"}, self.org.gate.do_not_contact)


class WaitingForAI(unittest.TestCase):
    def router(self, answers, seen):
        def adapter(route, payload):
            seen.append((route.name, payload.get("timeout")))
            return answers.pop(0)
        return Router(default_routes(), {p: adapter for p in ("gemini", "groq", "cloudflare", "openrouter")},
                      clock=lambda: datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))

    def test_a_person_waiting_gets_a_short_limit(self):
        seen = []
        self.router(["ok"], seen).call("reason", Sensitivity.INTERNAL, {"messages": []},
                                         priority=Priority.INTERACTIVE)
        self.assertLessEqual(seen[0][1], INTERACTIVE_TIMEOUT)

    def test_an_empty_answer_goes_to_the_next_route(self):
        seen = []
        res = self.router(["  ", "real"], seen).call("reason", Sensitivity.PUBLIC, {"messages": []},
                                                      priority=Priority.INTERACTIVE)
        self.assertIsInstance(res, CallResult)
        self.assertEqual(res.output, "real")
        self.assertEqual(len(seen), 2)



def wa_refusing(code, status=400):
    return WhatsAppSender("tok", "555", client=mock_http(lambda r: httpx.Response(
        status, json={"error": {"message": "x", "type": "OAuthException", "code": code, "fbtrace_id": "f"}})))


class WhatsAppErrors(unittest.TestCase):
    def test_bad_number_and_malformed_are_permanent(self):
        for code in (131026, 131030, 131009, 100, 132001):
            with self.assertRaises(SendError) as caught:
                wa_refusing(code).send("9199", "hi")
            self.assertTrue(caught.exception.permanent, code)
            self.assertIn(str(code), str(caught.exception))
            self.assertNotIn("tok", str(caught.exception))

    def test_window_rate_limits_and_token_are_tried_again(self):
        for code in (131047, 130429, 131048, 131056, 190, 131000):
            with self.assertRaises(SendError) as caught:
                wa_refusing(code).send("9199", "hi")
            self.assertFalse(caught.exception.permanent, code)
        s = WhatsAppSender("tok", "555", client=mock_http(lambda r: httpx.Response(502, text="bad gateway")))
        with self.assertRaises(SendError) as caught:
            s.send("9199", "hi")
        self.assertFalse(caught.exception.permanent)

    def test_template_errors_too(self):
        with self.assertRaises(SendError) as caught:
            wa_refusing(132001).send_template("9199", "missing_template")
        self.assertTrue(caught.exception.permanent)

    def test_a_bad_number_is_not_retried_for_ever(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"),
                   TEAM_IDS="whatsapp:919900000001=dhruva", TEAM_ROLES="dhruva=founder")
        org = build_org(Settings(), env=env, senders={"whatsapp": wa_refusing(131026)})
        org.message("dhruva", "Brief for today")
        org.deliver()
        self.assertEqual(org.outbox.messages, [])                 # shown on the screens instead
        self.assertIn("Brief for today", str(org.notices.items))


class OutboxTrim(unittest.TestCase):
    def test_more_than_the_saved_limit_is_said(self):
        from app.wiring import OUTBOX_SAVED
        from app.wiring_ops import health_issues

        class Down(FakeSender):
            def send(self, *a, **k):
                try:
                    raise httpx.ConnectError("down")
                except httpx.ConnectError as exc:
                    raise SendError("no network") from exc
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": Down()})
        for n in range(OUTBOX_SAVED + 5):
            org.outbox.send("telegram", "100", f"m{n}")
        org.deliver()
        self.assertEqual(org.outbox_trimmed, 5)
        saved = org.journal.records("outbox")[0]["messages"]
        self.assertEqual(len(saved), OUTBOX_SAVED)
        self.assertEqual(saved[-1]["text"], f"m{OUTBOX_SAVED + 4}")
        self.assertIn("past the 200 that survive a restart", org.delivery_errors[-1])
        issues = health_issues(org, datetime.now(timezone.utc))
        self.assertIn("outbox_trim", issues)
        self.assertIn("oldest 5 would be lost", issues["outbox_trim"])
        n = len(org.delivery_errors)
        org.deliver()                                             # said once, not on every save
        self.assertEqual(len([e for e in org.delivery_errors[n:] if e.startswith("outbox:")]), 0)


if __name__ == "__main__":
    unittest.main()
