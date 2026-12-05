"""Runs the kit's voice tests (written for pytest) under unittest, plus the interruption classifier."""
import unittest

from app.voice.chatterbox_tts import classify_interruption
from tests import test_voice_pipeline as kit


class TestKitVoice(unittest.TestCase):
    def test_kit_tests(self):
        for name in dir(kit):
            if name.startswith("test_"):
                with self.subTest(name):
                    getattr(kit, name)()

    def test_interruptions(self):
        self.assertEqual(classify_interruption("t", 140), "NOISE")
        self.assertEqual(classify_interruption("hmm", 260), "BACKCHANNEL")
        self.assertEqual(classify_interruption("wait, show December only", 700), "BARGE_IN")
        self.assertEqual(classify_interruption("show me the leads instead", 900), "BARGE_IN")


if __name__ == "__main__":
    unittest.main()
