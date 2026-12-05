"""Voice turn-taking primitives from the redesign kit (app/voice/pipeline.py)."""
import unittest

from app.voice.pipeline import (PreRollRingBuffer, UtteranceAccumulator, VoiceConfig, classify_interruption,
                                is_backchannel)


class TestPipeline(unittest.TestCase):
    def test_pre_roll_preserves_opening_frames(self):
        acc = UtteranceAccumulator(VoiceConfig(frame_ms=20, pre_roll_ms=100, min_speech_ms=40, endpoint_silence_ms=60))
        for f in (b"P1", b"P2", b"P3", b"S1", b"S2", b"S3", b"Z1", b"Z2"):
            self.assertIsNone(acc.push_frame(f, f.startswith(b"S")))       # a short pause doesn't end the turn
        utterance = acc.push_frame(b"Z3", False)
        self.assertTrue(utterance.startswith(b"P1P2P3S1S2"))
        self.assertTrue(utterance.endswith(b"S3Z1Z2Z3"))

    def test_a_click_is_not_speech(self):
        acc = UtteranceAccumulator(VoiceConfig(frame_ms=20, pre_roll_ms=60, min_speech_ms=60, endpoint_silence_ms=40))
        self.assertIsNone(acc.push_frame(b"N1", True))
        for f in (b"Z1", b"Z2", b"Z3"):
            self.assertIsNone(acc.push_frame(f, False))

    def test_ring_buffer_capacity(self):
        rb = PreRollRingBuffer(max_frames=3)
        for b in (b"1", b"2", b"3", b"4"):
            rb.push(b)
        self.assertEqual((len(rb), rb.drain(), len(rb)), (3, b"234", 0))
        with self.assertRaises(ValueError):
            PreRollRingBuffer(0)

    def test_backchannel(self):
        for t in ("Hmm.", "okay", "uh-huh!"):
            self.assertTrue(is_backchannel(t), t)
        self.assertFalse(is_backchannel("Wait, only show me deadlines this month"))

    def test_interruptions(self):
        speaking = "Reviewing three open STEM grant opportunities for Anantam this quarter"
        self.assertEqual(classify_interruption("mm", 120, speaking), "NOISE")
        self.assertEqual(classify_interruption("okay", 300, speaking), "BACKCHANNEL")
        self.assertEqual(classify_interruption("three open STEM grant", 900, speaking), "ECHO")   # its own voice
        self.assertEqual(classify_interruption("wait, only December", 700, speaking), "BARGE_IN")
        self.assertEqual(classify_interruption("Arthur stop", 500, speaking), "BARGE_IN")
        self.assertEqual(classify_interruption("show me the leads instead", 900, speaking), "BARGE_IN")
        self.assertEqual(classify_interruption("nice", 250, speaking), "BACKCHANNEL")


if __name__ == "__main__":
    unittest.main()
