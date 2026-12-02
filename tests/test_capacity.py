"""A simulated day of load against the published free limits (docs/research/2026-12-02-free-tier-limits.md).

Fake providers only. Gemini is dead all day (the founder's worry), and no pool is installed.
Run this file directly to print the usage table.
"""
import json
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx

from app.config import Settings
from app.core.facts import Sensitivity
from app.router.adapters import OBSERVED_LIMITS, build_router
from app.router.policy import CallResult, Priority

START = datetime(2026, 12, 3, 1, 30, tzinfo=timezone.utc)      # 07:00 IST
ENV = {"GROQ_API_KEY": "g", "CLOUDFLARE_API_TOKEN": "c", "CLOUDFLARE_ACCOUNT_ID": "a",
       "GEMINI_API_KEY": "x", "CORE_CPU_URL": "http://127.0.0.1:11434/v1"}


class Providers:
    """Groq: 30 requests and 8,000 tokens a minute, 1,000 requests and 200,000 tokens a day.
    Cloudflare: 10,000 neurons a day. Gemini: always out."""

    def __init__(self, now):
        self.now = now
        self.groq: list[tuple[datetime, int]] = []
        self.neurons = 0.0
        self.refused = Counter()

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "generativelanguage" in url:
            return self.no("gemini", 3600)
        if url.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "approved"})
        body = json.loads(req.content)
        sent = sum(len(m["content"]) for m in body["messages"]) // 4
        got = body.get("max_tokens", 300)
        text = "x" * (got * 4)
        if "groq.com" in url:
            minute = [t for at, t in self.groq if self.now[0] - at < timedelta(minutes=1)]
            if len(self.groq) >= 1000 or sum(t for _, t in self.groq) + sent + got > 200_000:
                return self.no("groq-day", 3600 * 6)
            if len(minute) >= 30 or sum(minute) + sent + got > 8000:
                return self.no("groq-minute", 60)
            self.groq.append((self.now[0], sent + got))
        elif "cloudflare" in url:
            cost = (sent * 4119 + got * 34868) / 1_000_000
            if self.neurons + cost > 10_000:
                return self.no("cloudflare-day", 3600 * 6)
            self.neurons += cost
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    def no(self, why, wait):
        self.refused[why] += 1
        return httpx.Response(429, headers={"retry-after": str(wait)})


def job(capability, sensitivity, priority, tokens_in=0, tokens_out=0, audio=False):
    payload = {"audio": b"0" * 100} if audio else {
        "messages": [{"role": "user", "content": "a" * (tokens_in * 4)}], "max_tokens": tokens_out}
    return capability, sensitivity, priority, payload


def a_day(scale=1):
    """The handoff's load: 100 emails sorted, 20 drafts, the brief, voice notes, plus conversation and research."""
    P, INT, C, X = (Sensitivity.PUBLIC, Sensitivity.INTERNAL, Sensitivity.CONFIDENTIAL, Sensitivity.PARTICIPANT)
    live, batch = Priority.INTERACTIVE, Priority.BATCH
    jobs = []
    jobs += [job("classify", C, batch, 1000, 5)] * (100 * scale)
    jobs += [job("draft", INT, batch, 800, 500)] * (20 * scale)
    jobs += [job("converse", INT, live, 1500, 300)] * (30 * scale)       # talking to A.R.T.H.U.R., brief included
    jobs += [job("transcribe", C, live, audio=True)] * (10 * scale)
    jobs += [job("extract", P, batch, 3000, 800)] * (15 * scale)
    jobs += [job("classify", X, batch, 200, 20)] * 2
    return sorted(range(len(jobs)), key=lambda i: (i * 61) % len(jobs)), jobs


def simulate(scale=1):
    OBSERVED_LIMITS.clear()
    now = [START]
    providers = Providers(now)
    router = build_router(Settings(), env=ENV, claude_lane_active=False,
                          client=httpx.Client(transport=httpx.MockTransport(providers)))
    router.clock = lambda: now[0]
    order, jobs = a_day(scale)
    step = timedelta(hours=14) / len(jobs)                              # spread over a working day
    results = []
    for i in order:
        capability, sensitivity, priority, payload = jobs[i]
        results.append((jobs[i], router.call(capability, sensitivity, payload, priority=priority)))
        now[0] += step
    return router, providers, results


class TestCapacity(unittest.TestCase):
    def test_a_normal_day_loses_nothing(self):
        _, providers, results = simulate()
        self.assertEqual([j[0] for j, r in results if not isinstance(r, CallResult)], [])
        self.assertLessEqual(providers.neurons, 10_000)
        for j, r in results:
            if j[1] is Sensitivity.PARTICIPANT:
                self.assertEqual(r.route, "core-cpu")
            if j[1] in (Sensitivity.INTERNAL, Sensitivity.CONFIDENTIAL):
                self.assertNotIn(r.route, ("gemini-flash", "openrouter-free", "freellmapi-pool"))

    def test_conversation_survives_five_times_the_load(self):
        _, _, results = simulate(5)
        lost = [j[0] for j, r in results if j[2] is Priority.INTERACTIVE and not isinstance(r, CallResult)]
        self.assertEqual(lost, [])

    def test_a_burst_pushes_talk_to_the_backstop_but_answers_it(self):
        OBSERVED_LIMITS.clear()
        now = [START]
        router = build_router(Settings(), env=ENV, claude_lane_active=False,
                              client=httpx.Client(transport=httpx.MockTransport(Providers(now))))
        router.clock = lambda: now[0]
        for _ in range(20):                                             # twenty drafts inside one minute
            c, s, p, payload = job("draft", Sensitivity.INTERNAL, Priority.BATCH, 800, 500)
            router.call(c, s, payload, priority=p)
        for _ in range(2):
            c, s, p, payload = job("converse", Sensitivity.INTERNAL, Priority.INTERACTIVE, 1500, 300)
            self.assertEqual(router.call(c, s, payload, priority=p).route, "cf-small")


if __name__ == "__main__":
    for scale in (1, 3, 5, 10):
        router, providers, results = simulate(scale)
        by = Counter(r.route for _, r in results if isinstance(r, CallResult))
        lost = Counter(f"{j[0]}/{j[2].value}" for j, r in results if not isinstance(r, CallResult))
        talk = Counter(r.route for j, r in results if j[0] == "converse" and isinstance(r, CallResult))
        print(f"x{scale}: jobs {len(results)}, answered {dict(by)}")
        print(f"     conversation by {dict(talk)}")
        print(f"     lost {dict(lost)}; groq tokens {sum(t for _, t in providers.groq):,}, "
              f"cloudflare neurons {providers.neurons:,.0f}, refusals {dict(providers.refused)}")
