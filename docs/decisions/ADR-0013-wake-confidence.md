# ADR-0013: Wake word with a confidence check, and local ears

Date: 5 Dec 2026. Status: proposed (PR on claude/project-thread-1gib5y, based on claude/integration-v1).

## Context
PR 4 gave the browser a wake word ("Arthur" at the start or end), echo filtering, a follow-up window and barge-in.
The founder now wants Arthur always listening in the background (a separate thread builds the desktop app), and
never acting on a wake he isn't sure of. Browser speech recognition gives no reliable score and needs a tab open.

## Decision
1. `app/voice/wake_engine.py` is the one wake check every listener uses (desktop app, CLI, server API).
   Interface agreed with the background-app thread: `create_detector(phrase, **opts) -> WakeDetector`
   (`sample_rate`, `accept(pcm16) -> WakeHit | None`, `reset()`), `WakeGate.decide(hit) -> act|confirm|ignore`.
2. Two stages. openWakeWord (Apache-2.0 code) with a model trained on "Arthur" scores every 80 ms on the PC's CPU;
   only an utterance whose peak passes 0.3 is transcribed. Local Whisper then must hear the name at the start or
   end. The scores are blended (0.55 wake, 0.45 Whisper x name match); a transcript without the name caps it at
   0.6 x the wake score. Without a wake model, every utterance past a cheap energy gate is transcribed (the "stt"
   engine). openWakeWord's own pretrained models are CC BY-NC-SA, so we use only a model we train ourselves.
3. The gate: act at >= 0.80, ask "Did you call me?" at >= 0.55, ignore below (sensitivity low/normal/high, or exact
   numbers, saved per person in the dashboard prefs). A yes acts on the original command, a no counts a false
   trigger; three noes in ten minutes raise both thresholds by 0.03 each (up to 0.09), then relax. Saying the name
   again within 2 s also confirms. Guards: 1.5 s cooldown after acting, clicks under 250 ms ignored, and while
   Arthur speaks only a wake clearing act_at + 0.10 at the start of the utterance (barge-in) acts; he never asks
   "Did you call me?" over his own voice.
4. Every decision's scores are logged (JSONL, capped at 5,000 lines, next to the database). The words are not
   logged unless the founder turns `wakeLogText` on. `/api/v1/live/wake/tuning` reads the log and suggests a
   sensitivity.
5. Ears through the router: new route `whisper-local` (faster-whisper via speaches on the PC, `WHISPER_URL`, private
   addresses only, any data class) with capabilities `transcribe` and `transcribe_scored` (text plus Whisper's
   confidence: exp(mean avg_logprob) x (1 - no_speech_prob)). When it is off, any permitted `transcribe` route
   answers without a score, which counts as 0.6: the gate then asks before acting. Nothing is queued when no route
   can hear.
6. Wake word scoring itself is signal processing on the device that owns the mic, not an AI call through the
   router: it runs every 80 ms, never leaves the PC, and has no paid or cloud path.

## Consequences
- Until the founder trains `arthur.onnx`, the wake check costs one local Whisper call per utterance; fine on the
  PC's GPU, and the energy gate keeps silence and room noise from reaching it.
- Thresholds are first guesses; the score log is how they get tuned from real use.
