"""The Claude lane through the Agent SDK: plan login only, capped, rests on the plan's limit. No real calls."""
import asyncio
import os
import sys
import types
import unittest
from dataclasses import dataclass, field
from unittest import mock

import httpx

from app.router import claude_lane_sdk as lane
from app.router.adapters import ProviderError, build_adapters
from app.router.check import check, table

NOW = 1_800_000_000.0


def ok(text="done", **extra):
    def fake(prompt, **kw):
        fake.calls.append((prompt, kw))
        return lane.Answer(text, model="claude-test", **extra)
    fake.calls = []
    return fake


class GuardTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in lane.PAID_ENV:
            os.environ.pop(k, None)

    def test_refuses_when_an_api_key_is_set(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-test-not-real"
        fake = ok()
        with self.assertRaises(ProviderError) as cm:
            lane.ask("hi", budget=lane.Budget(), sdk=fake)
        self.assertEqual(fake.calls, [])
        self.assertNotIn("sk-test-not-real", str(cm.exception))

    def test_cap_per_run(self):
        b = lane.Budget(max_calls=2, clock=lambda: NOW)
        fake = ok()
        lane.ask("a", budget=b, sdk=fake)
        lane.ask("b", budget=b, sdk=fake)
        with self.assertRaises(lane.ClaudeLaneLimit) as cm:
            lane.ask("c", budget=b, sdk=fake)
        self.assertEqual(len(fake.calls), 2)
        self.assertGreater(cm.exception.retry_after, 0)

    def test_plan_limit_rests_until_reset(self):
        b = lane.Budget(max_calls=5, clock=lambda: NOW)
        limited = ok("", limit={"status": "rejected", "resets_at": NOW + 7200})
        with self.assertRaises(lane.ClaudeLaneLimit) as cm:
            lane.ask("a", budget=b, sdk=limited, clock=lambda: NOW)
        self.assertAlmostEqual(cm.exception.retry_after, 7200, delta=1)
        fine = ok()
        with self.assertRaises(lane.ClaudeLaneLimit):       # still resting: no call is made
            lane.ask("b", budget=b, sdk=fine)
        self.assertEqual(fine.calls, [])

    def test_answer_served_while_limited_is_kept_but_lane_rests(self):
        b = lane.Budget(max_calls=5, clock=lambda: NOW)
        out = lane.ask("a", budget=b, sdk=ok("text", limit={"status": "rejected", "resets_at": NOW + 600}),
                       clock=lambda: NOW)
        self.assertEqual(out.text, "text")
        with self.assertRaises(lane.ClaudeLaneLimit):
            lane.ask("b", budget=b, sdk=ok())

    def test_limit_message_from_the_process_counts_as_a_limit(self):
        def boom(prompt, **kw):
            raise RuntimeError("Claude AI usage limit reached|1800003600")
        with self.assertRaises(lane.ClaudeLaneLimit):
            lane.ask("a", budget=lane.Budget(), sdk=boom)

    def test_other_failures_are_provider_errors(self):
        def boom(prompt, **kw):
            raise TimeoutError("slow")
        with self.assertRaises(ProviderError) as cm:
            lane.ask("a", budget=lane.Budget(), sdk=boom)
        self.assertNotIsInstance(cm.exception, lane.ClaudeLaneLimit)

    def test_reset_time_from_cli_text(self):
        self.assertEqual(lane._reset_from_text("Claude AI usage limit reached|1800003600"), 1800003600.0)
        self.assertIsNone(lane._reset_from_text("something else"))


@dataclass
class _Job:
    kind: str
    instructions: str = "Write it."
    context: str = "Facts."


class RunnerAndAdapterTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in lane.PAID_ENV:
            os.environ.pop(k, None)

    def test_research_jobs_get_web_tools_others_none(self):
        fake = ok()
        run = lane.lane_runner(lane.Budget(), sdk=fake)
        run(_Job("growth.leads"))
        run(_Job("social.caption"))
        self.assertEqual([kw["web"] for _, kw in fake.calls], [True, False])
        self.assertIn("Facts.", fake.calls[1][0])

    def test_adapter_passes_system_and_last_user_message(self):
        fake = ok("answer")
        call = lane.claude_lane_adapter(lane.Budget(), sdk=fake)
        out = call(None, {"messages": [{"role": "system", "content": "Be brief."},
                                       {"role": "user", "content": "Question?"}]})
        self.assertEqual(out, "answer")
        prompt, kw = fake.calls[0]
        self.assertEqual(prompt, "Question?")
        self.assertEqual(kw["system"], "Be brief.")

    def test_router_gets_the_adapter_only_when_switched_on(self):
        self.assertNotIn("claude_lane", build_adapters(env={}))
        self.assertIn("claude_lane", build_adapters(env={"CLAUDE_LANE_DIRECT": "1"}))


class SdkMessageTests(unittest.TestCase):
    """_sdk_ask against a stand-in for the claude_agent_sdk package (the real one needs a login)."""

    def fake_sdk(self, messages):
        m = types.ModuleType("claude_agent_sdk")

        @dataclass
        class TextBlock:
            text: str

        @dataclass
        class AssistantMessage:
            content: list
            model: str
            error: str | None = None

        @dataclass
        class RateLimitInfo:
            status: str
            resets_at: int | None = None

        @dataclass
        class RateLimitEvent:
            rate_limit_info: RateLimitInfo

        @dataclass
        class ResultMessage:
            subtype: str = "success"
            is_error: bool = False
            result: str | None = None
            usage: dict = field(default_factory=dict)
            api_error_status: int | None = None

        @dataclass
        class ClaudeAgentOptions:
            tools: list = field(default_factory=list)
            allowed_tools: list = field(default_factory=list)
            permission_mode: str | None = None
            max_turns: int | None = None
            model: str | None = None
            system_prompt: str | None = None
            setting_sources: list | None = None

        built = messages(TextBlock, AssistantMessage, RateLimitInfo, RateLimitEvent, ResultMessage)

        async def query(prompt, options):
            m.seen_options = options
            m.seen_env = {k for k in os.environ if k.startswith("ANTHROPIC_")}
            m.finished = False
            for x in built:
                yield x
            m.finished = True

        for c in (TextBlock, AssistantMessage, RateLimitInfo, RateLimitEvent, ResultMessage, ClaudeAgentOptions):
            setattr(m, c.__name__, c)
        m.query = query
        return mock.patch.dict(sys.modules, {"claude_agent_sdk": m}), m

    def test_reads_text_model_and_limit(self):
        patch, m = self.fake_sdk(lambda T, A, Info, E, R: [
            E(Info("allowed_warning", 1800003600)), A([T("OK")], "claude-sonnet-x"), R(result="OK")])
        with patch:
            ans = asyncio.run(lane._sdk_ask("hi", web=False, model=None, system=None))
        self.assertEqual((ans.text, ans.model, ans.limit["status"]), ("OK", "claude-sonnet-x", "allowed_warning"))
        self.assertEqual(m.seen_options.tools, [])          # no files, no shell
        self.assertEqual(m.seen_options.setting_sources, [])

    def test_rerouting_settings_are_hidden_from_the_lane_and_restored(self):
        patch, m = self.fake_sdk(lambda T, A, Info, E, R: [A([T("OK")], "c"), R(result="OK")])
        with patch, mock.patch.dict(os.environ, {"ANTHROPIC_MODEL": "auto", "ANTHROPIC_BASE_URL": "http://x"}):
            asyncio.run(lane._sdk_ask("hi", web=False, model=None, system=None))
            self.assertEqual(m.seen_env, set())
            self.assertEqual(os.environ["ANTHROPIC_MODEL"], "auto")

    def test_sign_in_failure_is_raised_after_the_stream_ends(self):
        patch, m = self.fake_sdk(lambda T, A, Info, E, R: [
            A([T("Not logged in")], "c", error="authentication_failed"), R(is_error=True)])
        with patch, self.assertRaises(ProviderError) as cm:
            asyncio.run(lane._sdk_ask("hi", web=False, model=None, system=None))
        self.assertIn("authentication_failed", str(cm.exception))
        self.assertTrue(m.finished)

    def test_429_result_becomes_a_rejected_limit(self):
        patch, _ = self.fake_sdk(lambda T, A, Info, E, R: [R(is_error=True, api_error_status=429)])
        with patch:
            ans = asyncio.run(lane._sdk_ask("hi", web=True, model=None, system=None))
        self.assertEqual(ans.limit["status"], "rejected")


class CheckTableTests(unittest.TestCase):
    def test_table_reports_each_route_without_key_values(self):
        def ai(request: httpx.Request) -> httpx.Response:
            if "groq" in request.url.host:
                return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]},
                                      headers={"x-ratelimit-remaining-requests": "999"})
            return httpx.Response(429, headers={"retry-after": "30"})
        env = {"GROQ_API_KEY": "gsk-secret-value", "GEMINI_API_KEY": "gem-secret-value"}
        from app.router.adapters import build_adapters as ba
        adapters = ba(client=httpx.Client(transport=httpx.MockTransport(ai)), env=env)
        rows = {r["route"]: r for r in check(env, adapters=adapters)}
        self.assertTrue(rows["groq-large"]["ok"])
        self.assertFalse(rows["gemini-flash"]["ok"])
        self.assertIn("429", rows["gemini-flash"]["note"])
        self.assertIn("CLOUDFLARE", rows["cf-small"]["note"])
        out = table(list(rows.values()))
        self.assertNotIn("secret-value", out)

    def test_claude_row_refuses_with_api_key(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-x"}):
            rows = check({}, claude=True)
        self.assertIn("refused", rows[-1]["note"])


if __name__ == "__main__":
    unittest.main()
