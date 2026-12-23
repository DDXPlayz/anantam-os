"""Turn-taking for the microphone: openings kept, short pauses ignored, clicks dropped."""
import unittest

from app.voice.pipeline import PreRollRingBuffer, UtteranceAccumulator, VoiceConfig


class TestVoicePipeline(unittest.TestCase):
    def test_pre_roll_preserves_opening_frames(self):
        cfg = VoiceConfig(frame_ms=20, pre_roll_ms=100, min_speech_ms=40, endpoint_silence_ms=60)
        acc = UtteranceAccumulator(cfg)

        # 3 silent pre-roll frames before speech starts
        self.assertIsNone(acc.push_frame(b"P1", False))
        self.assertIsNone(acc.push_frame(b"P2", False))
        self.assertIsNone(acc.push_frame(b"P3", False))

        # 2 speech frames cross min_speech_ms=40ms -> captures pre-roll + speech
        self.assertIsNone(acc.push_frame(b"S1", True))
        self.assertIsNone(acc.push_frame(b"S2", True))
        self.assertIsNone(acc.push_frame(b"S3", True))

        # Brief pause (40ms < 60ms endpoint) must NOT prematurely dispatch
        self.assertIsNone(acc.push_frame(b"Z1", False))
        self.assertIsNone(acc.push_frame(b"Z2", False))

        # 3rd silent frame hits 60ms -> emits complete utterance including pre-roll
        utterance = acc.push_frame(b"Z3", False)
        self.assertIsNotNone(utterance)
        self.assertTrue(utterance.startswith(b"P1P2P3S1S2"))
        self.assertTrue(utterance.endswith(b"S3Z1Z2Z3"))

    def test_transient_noise_does_not_trigger_utterance(self):
        cfg = VoiceConfig(frame_ms=20, pre_roll_ms=60, min_speech_ms=60, endpoint_silence_ms=40)
        acc = UtteranceAccumulator(cfg)

        # Single 20ms click/cough should reset without entering speech
        self.assertIsNone(acc.push_frame(b"N1", True))
        self.assertIsNone(acc.push_frame(b"Z1", False))
        self.assertIsNone(acc.push_frame(b"Z2", False))
        self.assertIsNone(acc.push_frame(b"Z3", False))

    def test_ring_buffer_capacity(self):
        rb = PreRollRingBuffer(max_frames=3)
        for b in (b"1", b"2", b"3", b"4"):
            rb.push(b)
        self.assertEqual(len(rb), 3)
        self.assertEqual(rb.drain(), b"234")
        self.assertEqual(len(rb), 0)


if __name__ == "__main__":
    unittest.main()
