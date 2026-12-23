"""What the screens show about departments, work and messages is the server's own state, and only what the person may
see. Plus the voice check tool, with stand-in services."""
import unittest

from app.router import probe
from app.router.policy import Router, default_routes
from app.router.adapters import with_availability
from tests.test_command_center import Base
from tools.voice_check import check


class TestPicture(Base):
    def test_departments_and_work_follow_the_board(self):
        dept = {d["id"]: d for d in self.picture()["departments"]}
        self.assertEqual(len(dept), 10)
        self.assertEqual({d["state"] for d in dept.values()}, {"idle"})
        said = self.post("/dashboard/talk", {"text": "critique our pitch"}).json()
        self.assertIn("W1", said["messages"][0])
        s = self.picture()
        self.assertEqual({d["id"]: d["state"] for d in s["departments"]}["critic"], "working")
        self.assertEqual([w["id"] for w in s["work"]["open"]], ["W1"])
        self.post("/dashboard/talk", {"text": "cancel W1"})
        s = self.picture()
        self.assertEqual((s["work"]["open"], s["work"]["recent"][0]["status"]), ([], "cancelled"))

    def test_claude_is_not_shown_as_running_when_it_is_not(self):
        self.assertFalse(self.picture()["claude"]["on"])

    def test_messages_are_read_one_by_one_and_only_your_own(self):
        me = self.picture()["person"]
        mine, other = self.org.notices.add(me, "The brief is ready."), self.org.notices.add("someone", "private")
        self.assertEqual([n["text"] for n in self.picture()["notices"]], ["The brief is ready."])
        url = "/api/v1/live/notices/{}/read"
        self.assertEqual(self.post(url.format(mine.id), {}, csrf=False).status_code, 403)
        self.post(url.format(other.id), {})
        self.assertFalse(other.read)
        self.assertEqual(self.post(url.format(mine.id), {}).json()["state"]["notices"], [])


class TestVoiceCheck(unittest.TestCase):
    def router(self, hears):
        env = {"KOKORO_URL": "http://127.0.0.1:8880", "WHISPER_URL": "http://127.0.0.1:8001"}
        r = Router(with_availability(default_routes(), env), {
            "kokoro": lambda route, p: p["speak"].encode(),
            "whisper_local": lambda route, p: hears(p["audio"].decode())})
        r.local_env = env
        return r

    def run_check(self, up, hears):
        saved, probe.answers = probe.answers, lambda url, get=None: up
        try:
            return check(self.router(hears), lambda line: None)
        finally:
            probe.answers = saved

    def test_it_passes_only_when_every_word_comes_back(self):
        self.assertTrue(self.run_check(True, lambda t: t.lower()))
        self.assertFalse(self.run_check(True, lambda t: "what are we walking on"))
        self.assertFalse(self.run_check(False, lambda t: t))


if __name__ == "__main__":
    unittest.main()
