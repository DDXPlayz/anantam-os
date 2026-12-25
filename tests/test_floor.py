"""One slow AI answer holds up nobody else, and the records are still changed by one at a time (ADR-0023)."""
import contextvars
import os
import tempfile
import threading
import time
import unittest

import httpx

from app.api.main import AppState, Secrets
from app.channels.model import InboundMessage
from app.channels.telegram_poll import TelegramPoller
from app.config import Settings
from app.core.floor import Floor, stepping_aside, staying
from app.wiring import build_org
from app.workflows.work import Capability, WorkBoard, WorkStatus, done
from app.core.events import AuditLog, EventLog
from tests.test_e2e_loop import ENV, FakeSender

WAIT = 5


class FloorRules(unittest.TestCase):
    def setUp(self):
        self.floor = Floor(at_once=4)
        self.addCleanup(self.floor.shutdown)

    def test_others_go_on_while_one_waits_outside(self):
        go, said = threading.Event(), []

        def slow():
            with stepping_aside():
                go.wait(WAIT)
            said.append("slow")
        a = self.floor.submit(slow)
        self.floor.submit(said.append, "quick").result(WAIT)
        go.set()
        a.result(WAIT)
        self.assertEqual(said, ["quick", "slow"])

    def test_never_two_at_once(self):
        inside, most = [], []

        def work():
            for _ in range(3):
                inside.append(1)
                most.append(len(inside))
                time.sleep(0.001)
                inside.pop()
                with stepping_aside():
                    time.sleep(0.002)
        for f in [self.floor.submit(work) for _ in range(12)]:
            f.result(WAIT)
        self.assertEqual(max(most), 1)

    def test_one_persons_messages_keep_their_order(self):
        go, said = threading.Event(), []

        def first():
            with stepping_aside():
                go.wait(WAIT)
            said.append(1)
        a = self.floor.submit_for("dhruva", first)
        b = self.floor.submit_for("dhruva", said.append, 2)
        self.floor.submit_for("meera", said.append, "meera").result(WAIT)
        self.assertFalse(b.done())
        go.set()
        a.result(WAIT), b.result(WAIT)
        self.assertEqual(said, ["meera", 1, 2])

    def test_staying_keeps_the_floor(self):
        said = []

        def whole():
            with staying(), stepping_aside():
                time.sleep(0.05)
            said.append("whole")
        a = self.floor.submit(whole)
        self.floor.submit(said.append, "next").result(WAIT)
        a.result(WAIT)
        self.assertEqual(said, ["whole", "next"])

    def test_a_fault_gives_the_floor_back(self):
        def bad():
            with stepping_aside():
                raise ValueError("x")
        with self.assertRaises(ValueError):
            self.floor.submit(bad).result(WAIT)
        self.assertEqual(self.floor.submit(lambda: 7).result(WAIT), 7)

    def test_context_comes_along(self):
        v = contextvars.ContextVar("v", default=0)
        v.set(3)
        self.assertEqual(self.floor.submit(v.get).result(WAIT), 3)

    def test_shutdown_finishes_what_was_asked(self):
        said = []
        fs = [self.floor.submit(said.append, i) for i in range(20)]
        self.floor.shutdown()
        self.assertEqual((len(said), all(f.done() for f in fs)), (20, True))


class SlowAI(unittest.TestCase):
    """The real message path, with an AI that takes its time."""

    def setUp(self):
        self.go, self.asked = threading.Event(), threading.Event()
        self.addCleanup(self.go.set)
        from app.router.policy import Router, default_routes

        def slow(route, payload):
            self.asked.set()
            self.go.wait(WAIT)
            return "Here is what I think."
        router = Router(default_routes(), {p: slow for p in ("gemini", "groq", "cloudflare", "openrouter")})
        env = dict(ENV, AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"), TEAM_IDS=ENV["TEAM_IDS"])
        self.tg = FakeSender()
        self.org = build_org(Settings(), env=env, router=router, senders={"telegram": self.tg})
        self.state = AppState(Secrets(None, None, None), self.org.dispatcher, outbox=self.org.outbox, org=self.org,
                              router=router)
        self.addCleanup(self.state.worker.shutdown)
        self.chats = [k.split(":")[1] for k in self.org.dispatcher.team][:2]

    def send(self, chat, text, n):
        return self.state.take(InboundMessage("telegram", chat, text=text, message_id=str(n)))

    def test_a_slow_answer_does_not_hold_up_someone_else(self):
        one, two = self.chats
        a = self.send(one, "what do you make of our chances of filling a hall on a rainy weekday?", 1)
        self.assertTrue(self.asked.wait(WAIT))
        b = self.send(two, "help", 2)
        b.result(WAIT)
        self.assertFalse(a.done())
        self.assertEqual({to for to, _, _ in self.tg.sent}, {two})
        c = self.send(one, "help", 3)                                  # their own next message waits its turn
        time.sleep(0.05)
        self.assertFalse(c.done())
        self.go.set()
        a.result(WAIT), c.result(WAIT)
        mine = [t for to, t, _ in self.tg.sent if to == one]
        self.assertIn("Here is what I think", mine[0])

    def test_news_for_a_chat_in_the_middle_of_an_answer_comes_after_it(self):
        one = self.chats[0]
        a = self.send(one, "what do you make of our chances of filling a hall on a rainy weekday?", 1)
        self.assertTrue(self.asked.wait(WAIT))

        def news():
            self.org.outbox.send("telegram", one, "News from the scheduler")
            self.org.deliver()
        self.state.worker.submit(news).result(WAIT)
        self.assertEqual(self.tg.sent, [])
        self.go.set()
        a.result(WAIT)
        said = [t for _, t, _ in self.tg.sent]
        self.assertIn("News from the scheduler", said)
        self.assertTrue(any("Here is what I think" in t for t in said))


class Board(unittest.TestCase):
    def setUp(self):
        self.board, self.floor = WorkBoard(EventLog(), AuditLog()), Floor()
        self.addCleanup(self.floor.shutdown)
        self.go, self.started, self.starts = threading.Event(), threading.Event(), []
        self.addCleanup(self.go.set)

        def slow(w, inputs):
            self.starts.append(w.id)
            self.started.set()
            with stepping_aside():
                self.go.wait(WAIT)
            return done("written")
        self.board.register(Capability("slow", "social", "slow", (), slow))
        self.board.register(Capability("quick", "social", "quick", (), lambda w, i: done("ok")))

    def test_a_slow_item_is_started_once_and_the_rest_goes_on(self):
        w = self.board.add("slow", "Slow")
        a = self.floor.submit(self.board.advance)
        self.assertTrue(self.started.wait(WAIT))
        q = self.board.add("quick", "Quick")
        self.floor.submit(self.board.advance).result(WAIT)
        self.assertIs(q.status, WorkStatus.DONE)
        self.go.set()
        a.result(WAIT)
        self.assertEqual((w.status, self.starts), (WorkStatus.DONE, [w.id]))

    def test_cancelled_while_starting_stays_cancelled(self):
        w = self.board.add("slow", "Slow")
        a = self.floor.submit(self.board.advance)
        self.assertTrue(self.started.wait(WAIT))
        self.floor.submit(self.board.cancel, w.id, "dhruva").result(WAIT)
        self.go.set()
        a.result(WAIT)
        self.assertIs(w.status, WorkStatus.CANCELLED)


class Polling(unittest.TestCase):
    def test_an_open_answer_is_kept_at_telegram_and_nobody_waits_for_it(self):
        from concurrent.futures import Future
        kept = [{"update_id": n, "message": {"message_id": n, "from": {"id": n}, "text": str(n)}} for n in (5, 6)]
        offsets, futures = [], {}

        def server(request):
            import json
            offset = json.loads(request.content).get("offset", 0)
            offsets.append(offset)
            return httpx.Response(200, json={"result": [u for u in kept if u["update_id"] >= offset]})

        def handle(msg):
            futures[msg.text] = Future()
            return futures[msg.text]
        p = TelegramPoller("t", handle, client=httpx.Client(transport=httpx.MockTransport(server)))
        self.assertEqual(p.poll_once(0), 2)
        futures["6"].set_result(None)
        self.assertGreater(p.pause_seconds, 0)
        self.assertEqual(p.poll_once(0), 0)                            # shown again, not handled again
        self.assertEqual(offsets[-1], 5)                               # 5 is still open: a crash now loses nothing
        futures["5"].set_exception(ValueError("x"))
        self.assertEqual(p.poll_once(0), 0)
        self.assertEqual((offsets[-1], len(p.handler_errors), p.pause_seconds), (7, 1, 0.0))


if __name__ == "__main__":
    unittest.main()
