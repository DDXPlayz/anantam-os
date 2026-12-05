"""Unit tests for A.R.T.H.U.R. local-first voice pipeline."""

from app.voice.pipeline import PreRollRingBuffer, UtteranceAccumulator, VoiceConfig, is_backchannel


def test_pre_roll_preserves_opening_frames():
    cfg = VoiceConfig(frame_ms=20, pre_roll_ms=100, min_speech_ms=40, endpoint_silence_ms=60)
    acc = UtteranceAccumulator(cfg)

    # 3 silent pre-roll frames before speech starts
    assert acc.push_frame(b"P1", False) is None
    assert acc.push_frame(b"P2", False) is None
    assert acc.push_frame(b"P3", False) is None

    # 2 speech frames cross min_speech_ms=40ms -> captures pre-roll + speech
    assert acc.push_frame(b"S1", True) is None
    assert acc.push_frame(b"S2", True) is None
    assert acc.push_frame(b"S3", True) is None

    # Brief pause (40ms < 60ms endpoint) must NOT prematurely dispatch
    assert acc.push_frame(b"Z1", False) is None
    assert acc.push_frame(b"Z2", False) is None

    # 3rd silent frame hits 60ms -> emits complete utterance including pre-roll
    utterance = acc.push_frame(b"Z3", False)
    assert utterance is not None
    assert utterance.startswith(b"P1P2P3S1S2")
    assert utterance.endswith(b"S3Z1Z2Z3")


def test_transient_noise_does_not_trigger_utterance():
    cfg = VoiceConfig(frame_ms=20, pre_roll_ms=60, min_speech_ms=60, endpoint_silence_ms=40)
    acc = UtteranceAccumulator(cfg)

    # Single 20ms click/cough should reset without entering speech
    assert acc.push_frame(b"N1", True) is None
    assert acc.push_frame(b"Z1", False) is None
    assert acc.push_frame(b"Z2", False) is None
    assert acc.push_frame(b"Z3", False) is None


def test_backchannel_filter():
    assert is_backchannel("Hmm.") is True
    assert is_backchannel("okay") is True
    assert is_backchannel("uh-huh!") is True
    assert is_backchannel("Wait, only show me deadlines this month") is False


def test_ring_buffer_capacity():
    rb = PreRollRingBuffer(max_frames=3)
    for b in (b"1", b"2", b"3", b"4"):
        rb.push(b)
    assert len(rb) == 3
    assert rb.drain() == b"234"
    assert len(rb) == 0
