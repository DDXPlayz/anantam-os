"""The dashboard's wake word and turn logic (the JavaScript in the command center page), run in Node.

Covers "Arthur, good morning", "good morning, Arthur", the wake word with and without a greeting, words that only
sound close ("another", "author" mid-sentence), stripping the name before the text goes to the Dispatcher, and
Arthur not taking his own voice from the speakers for a command. Skipped when Node is not installed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "app" / "dashboard" / "arthur-command-center.html"
NODE = shutil.which("node")


def _wake_js() -> str:
    html = PAGE.read_text(encoding="utf-8")
    edit = re.search(r"      function editDist\(a, b\) \{.*?\n      \}\n", html, re.S).group(0)
    start = html.index("      // Wake word: whole words only")
    end = html.index("const ONLY_CUE")
    end = html.index("\n", end) + 1
    return edit + html[start:end]


def run(calls: list[tuple]) -> list:
    """Evaluate each (function, *args) call in the page's own code and return the results."""
    script = (
        "const state = { voice: { wakePhrase: 'arthur', echoText: '', echoUntil: 0 } };\n"
        + _wake_js()
        + "\nconst calls = " + json.dumps(calls) + ";\n"
        "const out = calls.map(([fn, ...args]) => {\n"
        "  if (fn === 'echo') { state.voice.echoText = args[0]; state.voice.echoUntil = Date.now() + 5000;"
        " return isEcho(args[1]); }\n"
        "  if (fn === 'cue') return ONLY_CUE.test(args[0]);\n"
        "  if (fn === 'results') return resultsConfidence(args[0].map(([t, c, f]) => Object.assign([{ transcript: t,"
        " confidence: c }], { isFinal: f })), args[1]);\n"
        "  return ({ detectWakePhrase, stripWake, wakeConfidence, localWakeDecision, isYes })[fn](...args);\n"
        "});\nprocess.stdout.write(JSON.stringify(out));\n"
    )
    res = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    if res.returncode:
        raise AssertionError(res.stderr)
    return json.loads(res.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class WakeWordTests(unittest.TestCase):
    def wakes(self, *phrases: str) -> list[bool]:
        return [r["matched"] for r in run([("detectWakePhrase", p) for p in phrases])]

    def test_name_at_start_or_end_wakes(self):
        self.assertEqual(self.wakes("Arthur, good morning", "good morning, Arthur", "Arthur", "hey Arthur",
                                    "okay arthur what's waiting", "Arthur make an instagram post about robots"),
                         [True] * 6)

    def test_common_mishearings_wake(self):
        self.assertEqual(self.wakes("arther are you there", "good morning arthor", "hey author", "author, status",
                                    "artur good morning"), [True, True, True, True, True])

    def test_sound_alikes_inside_a_sentence_do_not_wake(self):
        self.assertEqual(self.wakes("my mother called", "another one please", "the author of the book",
                                    "ask the other team", "this is authority", "rather not", "further notice",
                                    "good morning everyone"), [False] * 8)

    def test_name_is_removed_but_the_request_is_kept(self):
        got = run([("stripWake", t) for t in ("Arthur, good morning", "good morning, Arthur",
                                               "hey Arthur, make a post about our robotics club",
                                               "can you check the approvals arthur", "Arthur")])
        self.assertEqual(got, ["good morning", "good morning", "make a post about our robotics club",
                               "can you check the approvals", ""])

    def test_text_without_the_name_is_unchanged(self):
        self.assertEqual(run([("stripWake", "what is waiting for me")]), ["what is waiting for me"])

    def test_arthurs_own_voice_is_not_a_command(self):
        spoken = "Good evening, sir. Two approvals and one job waiting for you."
        got = run([("echo", spoken, "two approvals and one job waiting for you"),
                   ("echo", spoken, "stop and show me the approvals instead")])
        self.assertEqual(got, [True, False])

    def test_a_bare_stop_is_not_sent_as_a_request(self):
        self.assertEqual(run([("cue", "stop"), ("cue", "wait!"), ("cue", "stop the newsletter post")]),
                         [True, True, False])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(NODE, "node is not installed")
class WakeConfidenceTests(unittest.TestCase):
    """ADR-0013: the page judges the recogniser's confidence before it acts on "Arthur"."""

    def test_recogniser_confidence_from_final_results_only(self):
        got = run([("results", [["arthur", 0.0, False]], 0),
                   ("results", [["arthur", 0.91, True], ["what's next", 0.74, True]], 0),
                   ("results", [["old words", 0.2, True], ["arthur", 0.9, True]], 1)])
        self.assertEqual(got, [None, 0.74, 0.9])

    def test_name_match_times_recogniser_confidence(self):
        th = {"act_at": 0.8, "confirm_at": 0.55}
        got = run([("wakeConfidence", 0.98, 0.93), ("wakeConfidence", 0.98, None), ("wakeConfidence", 0.8, 0.9),
                   ("wakeConfidence", 0.8, 0.5)])
        self.assertEqual(got, [0.911, 0.804, 0.72, 0.4])
        self.assertEqual(run([("localWakeDecision", c, th) for c in got]), ["act", "act", "confirm", "ignore"])

    def test_a_clear_arthur_acts_and_author_is_checked_first(self):
        clear = run([("detectWakePhrase", "Arthur what's next")])[0]["score"]
        sound_alike = run([("detectWakePhrase", "hey author what's next")])[0]["score"]
        th = {"act_at": 0.8, "confirm_at": 0.55}
        got = run([("localWakeDecision", round(clear * 0.9, 3), th),
                   ("localWakeDecision", round(sound_alike * 0.9, 3), th)])
        self.assertEqual(got, ["act", "confirm"])

    def test_yes_answers(self):
        self.assertEqual(run([("isYes", t) for t in ("yes", "Yeah go on", "haan", "no", "what time is it")]),
                         [True, True, True, False, False])

