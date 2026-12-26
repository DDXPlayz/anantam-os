import contextlib
import io
import unittest

from tools import local_check


class LocalCheckTest(unittest.TestCase):
    def run_setup(self, env):
        local_check.results.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            local_check.check_setup(env)
        return {what: level for level, what, _ in local_check.results}, out.getvalue()

    def test_founder_needs_a_dashboard_chat_id(self):
        env = {"GROQ_API_KEY": "gsk_ZQXVALUE", "DASHBOARD_SECRET": "x" * 20, "TEAM_ROLES": "dhruva=founder"}
        levels, _ = self.run_setup(env)
        self.assertEqual(levels["Founder can talk on the dashboard"], "FAIL")
        levels, _ = self.run_setup(dict(env, TEAM_IDS="telegram:1=dhruva,dashboard:dhruva=dhruva"))
        self.assertEqual(levels["Founder can talk on the dashboard"], "PASS")

    def test_never_prints_a_value_and_flags_outgoing_and_paid_keys(self):
        env = {"GROQ_API_KEY": "gsk_ZQXVALUE", "DASHBOARD_SECRET": "ZQXDASH" * 3,
               "TELEGRAM_BOT_TOKEN": "123:ZQXTOKEN", "ANTHROPIC_API_KEY": "sk-ant-ZQX"}
        levels, printed = self.run_setup(env)
        self.assertNotIn("ZQX", printed)
        self.assertEqual(levels["Telegram account"], "WARN")
        self.assertEqual(levels["ANTHROPIC_API_KEY is set"], "FAIL")
        self.assertEqual(levels["Outreach email account"], "PASS")

    def test_missing_env_fails(self):
        levels, _ = self.run_setup({})
        self.assertEqual(levels[".env"], "FAIL")


if __name__ == "__main__":
    unittest.main()
