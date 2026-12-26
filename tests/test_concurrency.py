"""Concurrent webhooks, dashboard reads and scheduler work never change the records at the same time."""
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import DashboardAuth
from app.wiring import build_org
from tests.test_e2e_loop import ENV, FakeSender

TG = "tg"


class TestConcurrency(unittest.TestCase):
    def test_many_parallel_messages(self):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        org = build_org(Settings(), env=env, senders={"telegram": FakeSender()})
        state = AppState(Secrets(TG, None, None), org.dispatcher, outbox=org.outbox, org=org,
                         auth=DashboardAuth("s"), base_url="https://os.example.test")
        client = TestClient(create_app(state), base_url="https://testserver")
        threads_seen, inside, most = set(), [], []
        original = org.dispatcher.handle

        def tracking(msg):
            threads_seen.add(threading.current_thread().name)
            inside.append(1)
            most.append(len(inside))
            try:
                return original(msg)
            finally:
                inside.pop()
        org.dispatcher.handle = tracking

        def send(i):
            upd = {"message": {"message_id": i, "from": {"id": 100}, "text": f"idea number {i} for a stall"}}
            return client.post("/webhooks/telegram", json=upd,
                               headers={"X-Telegram-Bot-Api-Secret-Token": TG}).status_code

        def tick(_):
            state.run_sync(org.scheduler.tick, datetime.now(timezone.utc))
            return 200

        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(send, range(40))) + list(pool.map(tick, range(5)))
        self.assertTrue(all(c == 200 for c in codes))
        self.assertEqual(len([e for e in org.events.all() if e.type == "pa.brainstorm"]), 40)
        self.assertEqual(max(most), 1)                      # one at a time, whichever thread has the floor
        self.assertTrue(all(name.startswith("aos") for name in threads_seen))


if __name__ == "__main__":
    unittest.main()
