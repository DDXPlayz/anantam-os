"""Demo mode: chat with the PA in the browser and see a populated dashboard, without any accounts."""
import unittest

from fastapi.testclient import TestClient

from app.demo import build_demo


class TestDemo(unittest.TestCase):
    def setUp(self):
        app, self.state, self.org = build_demo()
        self.c = TestClient(app)

    def test_chat_page_and_conversation(self):
        self.assertIn("A.R.T.H.U.R. (demo)", self.c.get("/demo").text)
        r = self.c.post("/demo/say", json={"text": "session done, about 30 kids"}).json()
        self.assertIn("Confirm 30 students", r["messages"][0]["text"])
        r = self.c.post("/demo/say", json={"text": "yes"}).json()
        texts = [m["text"] for m in r["messages"]]
        self.assertTrue(any("Confirmed with 30 students" in t for t in texts))
        card = [m for m in r["messages"] if m["buttons"]][0]          # the approval card comes back too
        approve = [b[0] for b in card["buttons"] if b[0].startswith("approve:")][0]
        r = self.c.post("/demo/say", json={"button": approve}).json()
        self.assertTrue(any("Approved" in m["text"] for m in r["messages"]))

    def test_dashboard_is_populated(self):
        page = self.c.get("/demo/dashboard").text
        self.assertIn("Example Foundation", page)
        self.assertIn("Sample Youth STEM Award", page)
        self.assertIn("Waiting for approval", page)

    def test_nothing_goes_anywhere(self):
        self.assertEqual(self.org.senders, {})
        self.assertIsNone(self.org.router)
        self.assertFalse(self.org.outreach.smtp.configured)


if __name__ == "__main__":
    unittest.main()
