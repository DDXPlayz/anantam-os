r"""Trial run: the real system doing a day of real work, with nothing leaving your PC.

    .venv\Scripts\python -m app.trial                 free AI keys from .env + your Claude Code for the Claude lane
    .venv\Scripts\python -m app.trial --no-claude     free models only; Claude lane jobs are listed, not done
    .venv\Scripts\python -m app.trial --lane-jobs 4   at most 4 Claude lane jobs (they use your Claude limits)

Unlike the demo, nothing here is canned. The real organisation is built with the real router (Groq, Gemini,
Cloudflare, the pool: whatever keys .env has), and the Claude lane jobs are done by your own Claude Code
(`claude -p`, your subscription; ANTHROPIC_API_KEY is removed from its environment so it never bills the API).

Synthetic inputs stand in for the outside world: a session report with generated photos, team notes, three
sample leads plus whatever leads Claude researches, and replies to the emails. Outside effects are captured
instead of sent: chat messages go to a recorder, email goes to an in-memory mailbox, publishing has no keys.

At the end it writes data/trial/<time>/report.md: what every department produced, which model produced it,
what was only a template, what failed, and what is still waiting.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

IST = timezone(timedelta(hours=5, minutes=30))
FOUNDER, LEAD = "1001", "1002"

# What the trial changes in the environment: our own test team, a mailbox that only exists in memory, and no
# credentials for anything that could reach a real person or a real account.
TRIAL_ENV = {
    "TEAM_IDS": f"telegram:{FOUNDER}=dhruva,telegram:{LEAD}=asha",
    "TEAM_ROLES": "dhruva=founder,asha=social_media_lead",
    "OUTREACH_EMAIL": "trial@anantam.invalid", "OUTREACH_APP_PASSWORD": "trial",
    "OUTREACH_SMTP_HOST": "smtp.invalid", "OUTREACH_IMAP_HOST": "imap.invalid",
    "SOCIAL_WRITER": "claude", "EMAIL_REVIEW": "campaign", "AOS_SCHEDULER": "0",
}
NEVER = ("TELEGRAM_BOT_TOKEN", "WHATSAPP_TOKEN", "IG_ACCESS_TOKEN", "FB_PAGE_TOKEN", "YOUTUBE_REFRESH_TOKEN",
         "BUFFER_API_KEY", "OUTREACH_MAILBOXES", "FOUNDER_EMAIL", "PUBLIC_BASE_URL", "LANE_TOKEN")

# Lane jobs that may look things up on the web; the rest get no tools at all.
WEB_KINDS = ("growth.leads", "social.trends", "opportunity", "strategy", "critic")
SKIP_KINDS = ("developer.build",)      # building code is for a development session, never a trial
# Only when the Claude lane did not write the campaign: a plain stand-in so sending, reply sorting and call
# scheduling still get exercised. Marked in the report; a real campaign is always written by the Claude lane.
STAND_IN_CAMPAIGN = """SUBJECT: Hands-on STEM sessions with {org}
BODY:
Hi {first_name},

{why_line} We're Anantam, a student-led team running hands-on STEM sessions in NGO schools in Delhi.
Would {org} be open to a 15-minute call?

Team Anantam
FOLLOWUP1:
Hi {first_name}, bringing this back to the top of your inbox. Team Anantam
FOLLOWUP2:
Hi {first_name}, last note from us. Happy to share more any time. Team Anantam"""

LANE_PROMPT = """You are doing one job for Anantam OS, a student-led STEM nonprofit's assistant system.
Do exactly what the instructions say, using only the context given (and public, official web pages if the job
is research). Never invent facts, numbers or email addresses. Reply with the finished result only, in exactly
the format the instructions ask for: no preamble, no notes to me.

INSTRUCTIONS:
{instructions}

CONTEXT:
{context}
"""


def trial_environment(base: dict[str, str], db_path: str) -> dict[str, str]:
    env = {k: v for k, v in base.items() if k not in NEVER}
    env.update(TRIAL_ENV)
    env["AOS_DB_PATH"] = db_path
    return env


# -- stand-ins for the outside world ------------------------------------------------------------------------

class Recorder:
    """Takes the place of Telegram: keeps every message, album and video instead of sending it."""
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.sent, self.media = files, [], []

    def send(self, to, text, buttons=None):
        self.sent.append((str(to), text, [(b.id, b.title) for b in (buttons or [])]))
        return {}

    def send_album(self, to, paths, caption=""):
        self.media.append((str(to), "album", list(paths)))

    def send_video(self, to, path, caption=""):
        self.media.append((str(to), "video", [path]))

    def send_document(self, to, path, caption=""):
        self.media.append((str(to), "document", [path]))

    def download(self, file_id):
        return self.files[file_id]


class MemorySMTP:
    sent: list[EmailMessage] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, password):
        pass

    def send_message(self, msg):
        MemorySMTP.sent.append(msg)


class MemoryIMAP:
    inbox: list[bytes] = []

    def login(self, user, password):
        pass

    def select(self, box):
        pass

    def uid(self, cmd, *args):
        if cmd == "search":
            return "OK", [" ".join(str(i + 1) for i in range(len(MemoryIMAP.inbox))).encode()]
        return "OK", [(b"1 (RFC822)", MemoryIMAP.inbox[int(args[0]) - 1])]

    def logout(self):
        MemoryIMAP.inbox = []


def email(frm: str, subject: str, body: str, n: int) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = frm, TRIAL_ENV["OUTREACH_EMAIL"], subject, f"<trial{n}@x>"
    m.set_content(body)
    return m.as_bytes()


def photos(n: int = 5) -> dict[str, bytes]:
    """Generated session photos: shapes and a label, no people, so no real faces leave anywhere."""
    import cv2
    import numpy as np
    out = {}
    for i in range(n):
        img = np.full((960, 720, 3), (30 + 20 * i, 40, 60), np.uint8)
        cv2.rectangle(img, (120, 300), (600, 620), (40, 160, 220), -1)
        cv2.circle(img, (200, 680), 60, (20, 20, 20), -1)
        cv2.circle(img, (520, 680), 60, (20, 20, 20), -1)
        cv2.putText(img, f"racer {i + 1}", (180, 220), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 4)
        out[f"photo{i}"] = cv2.imencode(".jpg", img)[1].tobytes()
    return out


# -- the Claude lane, done by the founder's own Claude Code --------------------------------------------------

def claude_code_runner(claude: str, timeout: int = 600):
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}

    def run(job) -> str:
        cmd = [claude, "-p", "--output-format", "text"]
        if job.kind.startswith(WEB_KINDS):
            cmd += ["--allowedTools", "WebSearch,WebFetch"]
        prompt = LANE_PROMPT.format(instructions=job.instructions, context=job.context)
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",  # noqa: S603
                           timeout=timeout, env=env)
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(f"claude exited {r.returncode}: {(r.stderr or r.stdout)[-300:]}")
        return r.stdout.strip()
    return run


# -- the day --------------------------------------------------------------------------------------------------

class Trial:
    def __init__(self, env: dict[str, str], *, client=None, lane_runner=None, lane_jobs: int = 12) -> None:
        from app.api.main import AppState, Secrets
        from app.config import Settings
        from app.router.adapters import build_router
        from app.wiring import build_org

        self.files = photos()
        self.tg = Recorder(self.files)
        settings = Settings()
        router = build_router(settings, env=env, client=client, claude_lane_active=lane_runner is not None)
        self.org = build_org(settings, env=env, router=router, senders={"telegram": self.tg})
        self.org.outreach.smtp.smtp_factory = MemorySMTP
        self.org.outreach.imap.imap_factory = MemoryIMAP
        MemorySMTP.sent, MemoryIMAP.inbox = [], []
        self.state = AppState(Secrets(), self.org.dispatcher, outbox=self.org.outbox, org=self.org)
        self.lane_runner, self.lane_budget = lane_runner, lane_jobs
        self.steps: list[dict] = []
        self.lane_done: list[dict] = []
        self.mid = 0

    # helpers
    def say(self, text: str = "", who: str = FOUNDER, *, media: list[str] = (), button: str | None = None) -> str:
        from app.channels.model import InboundMessage
        self.mid += 1
        before = len(self.tg.sent)
        self.state.process(InboundMessage("telegram", who, text=text, media_ids=list(media),
                                          media_kinds=["image"] * len(media), button_reply=button,
                                          message_id=str(self.mid)))
        return "\n---\n".join(t for to, t, _ in self.tg.sent[before:] if to == who)

    def job(self, name: str, now: datetime) -> None:
        job = next((j for j in self.org.scheduler.jobs if j.name == name), None)
        if job is None:
            raise LookupError(f"no scheduled job called {name}")
        job.run(now)
        self.org.deliver()

    def run_lane(self) -> int:
        done = 0
        while self.lane_runner is not None and self.lane_budget > 0:
            job = self.org.lane.claim_next()
            if job is None:
                break
            if job.kind.startswith(SKIP_KINDS):
                self.lane_done.append({"kind": job.kind, "seconds": 0, "result": "(skipped in a trial)"})
                job.status = type(job.status).DONE
                continue
            self.lane_budget -= 1
            t0 = time.monotonic()
            try:
                result = self.lane_runner(job)
                self.org.lane.complete(job.id, result)
                self.lane_done.append({"kind": job.kind, "seconds": round(time.monotonic() - t0),
                                       "result": result})
            except Exception as exc:  # one failed job must not end the trial
                job.status, job.claimed_at = type(job.status).QUEUED, None
                self.lane_done.append({"kind": job.kind, "seconds": round(time.monotonic() - t0),
                                       "error": f"{type(exc).__name__}: {exc}"})
                break
            self.org.deliver()
            done += 1
        return done

    def fallbacks(self, now: datetime) -> list[str]:
        """What happens when the Claude lane doesn't run in time: posts and captions go to free models after their
        timeouts; campaigns are never written by a free model, so the trial uses a marked stand-in for them."""
        later = now + timedelta(hours=19)
        out = [self.job(name, later) for name in ("post_request_timeout", "caption_timeout")]
        for job in [j for j in self.org.lane.queued() if j.kind == "outreach.campaign"]:
            self.org.lane.complete(job.id, STAND_IN_CAMPAIGN, written_by="trial stand-in, not the Claude lane")
            self.lane_done.append({"kind": job.kind, "seconds": 0,
                                   "result": "(trial stand-in: the Claude lane did not write this campaign)"})
            self.org.deliver()
            out.append("campaign: trial stand-in text")
        return out

    def approve_all(self, who: str = FOUNDER) -> list[str]:
        """The founder taps Approve on everything waiting (founder-only items need a second 'confirm')."""
        lines = []
        for r in list(self.org.desk.pending()):
            reply = self.say(button=f"approve:{r.id}", who=who)
            if "confirm" in reply.lower():
                reply = self.say("confirm", who=who)
            lines.append(f"{r.action.kind}: {reply[:160]}")
        return lines

    def step(self, title: str, fn) -> None:
        t0, before_calls, before_msgs = time.monotonic(), len(self.org.router.log), len(self.tg.sent)
        entry = {"title": title, "notes": [], "error": None}
        try:
            out = fn()
            if out:
                entry["notes"].extend(out if isinstance(out, list) else [str(out)])
        except Exception as exc:  # keep going: the report shows what broke
            entry["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=4)}"
        entry["seconds"] = round(time.monotonic() - t0, 1)
        entry["ai_calls"] = self.org.router.log[before_calls:]
        entry["messages"] = self.tg.sent[before_msgs:]
        self.steps.append(entry)
        print(f"  {'FAILED' if entry['error'] else 'ok':6} {title} ({entry['seconds']}s, "
              f"{len(entry['ai_calls'])} AI calls)", flush=True)

    # the day itself
    def run(self) -> None:
        now = datetime.now(timezone.utc)
        today = datetime.now(IST)
        s = self.step
        s("Morning brief", lambda: self.job("morning_brief", now))
        s("Founder asks for status", lambda: self.say("status"))
        s("Founder asks an open question", lambda: self.say(
            "What should we focus on this month to get our first sponsor?"))
        s("Research request", lambda: self.say("research CSR rules for funding STEM in schools in India"))
        s("Founder notes an upcoming session", lambda: [
            self.say(f"We have a workshop at the Sector 15 NGO school on {today.day}/{today.month}"),
            self.say("yes")])
        s("Session report with 5 photos", lambda: [
            self.say("session done at Sector 15 NGO school, 26 students built and tested wind tunnel racers"),
            *[self.say("", media=[p]) for p in self.files],
            self.org.fetch_media(), self.say("yes")])
        s("Team notes get routed", lambda: self.say(
            "notes: the Instagram grid looks messy; we should pitch two CSR teams; Riya can mentor robotics"))
        s("Founder asks for an Instagram post", lambda: self.say(
            "Arthur, make an Instagram post about our robotics club building line-following robots for the first "
            "time"))
        s("Sample leads and a campaign", lambda: [
            self.say("lead: Example Foundation | csr@example.org | csr | Funds STEM labs in Delhi government "
                     "schools | Priya Sharma"),
            self.say("lead: Sample Tech CSR | givingteam@sample-tech.example | company | Runs a coding-for-girls "
                     "CSR programme in NCR | Arjun Mehta"),
            self.say("lead: Demo Learning Trust | hello@demo-trust.example | foundation | Gives small grants "
                     "for hands-on science in NGO schools | Kavya Rao"),
            self.say("campaign: Arduino kits | csr | 3 CSR calls in December")])
        s("Growth engine, lead scout, opportunity scout", lambda: [
            self.job(name, now) for name in ("growth_daily", "lead_scout", "opportunity_scout")])
        s("Weekly strategy, critic, content plan, trends", lambda: [
            self.job(name, now) for name in ("strategy_weekly", "critic_monthly", "content_plan", "trend_scout")])
        s(f"Claude lane (your Claude Code, up to {self.lane_budget} jobs)", lambda: f"{self.run_lane()} jobs done")
        s("Founder approves everything waiting", self.approve_all)
        s("Claude lane, second pass", lambda: f"{self.run_lane()} jobs done")
        s("Lane jobs left over: the free-model fallbacks (as after the timeouts)", lambda: self.fallbacks(now))
        s("Founder approves the rest", self.approve_all)
        s("Outreach sends (to the in-memory mailbox)", lambda: [
            self.job("email_batch", now), *self.approve_all(), self.job("outreach_send", now),
            f"{len(MemorySMTP.sent)} emails captured"])
        s("Replies arrive and are sorted", self.replies)
        s("Founder gives availability; the lead picks a time", self.schedule_call)
        s("Weekly founder report", lambda: self.org.founder_report(now + timedelta(minutes=5)))

    def replies(self) -> list[str]:
        to = [str(m["To"]) for m in MemorySMTP.sent]
        bodies = ["Yes, happy to talk. Could we set up a call?",
                  "Thanks for writing. This sounds interesting; could you share a short deck and your budget?",
                  "Please remove me from your list, we are not interested."]
        MemoryIMAP.inbox = [email(addr, "Re: your email", bodies[i % 3], i) for i, addr in enumerate(to[:3])]
        MemoryIMAP.inbox.append(email("Neha <neha@school.example>", "Robotics workshop for our students?",
                                      "Hi, we run a school in Gurgaon and would love a robotics workshop for "
                                      "grade 8. Do you visit schools?", 90))
        MemoryIMAP.inbox.append(email("news@edtech-weekly.example", "This week in edtech",
                                      "Top 10 edtech stories. Unsubscribe anytime.", 91))
        counts = self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        return [f"inbox counts: {counts}", f"funnel: {self.org.outreach.pipeline_counts()}"]

    def schedule_call(self) -> list[str]:
        from app.departments.scheduling import slot_words
        out = [self.say("I'm free Thursday after 5")]
        out += self.approve_all()
        offered = [ld for ld in self.org.outreach.leads.values() if ld.proposed_slots]
        if not offered:
            return out + ["no lead was offered call times"]
        lead = offered[0]
        first = datetime.fromisoformat(lead.proposed_slots[0])
        MemoryIMAP.inbox = [email(lead.email, "Re: call", f"{slot_words(first)} works for us. See you then.", 92)]
        self.org.outreach.read_inbox(datetime.now(timezone.utc))
        self.org.deliver()
        return out + [f"{lead.org}: stage {lead.stage.value}, meeting at {lead.meeting_at}", self.say("calls")]

    # the report
    def report(self) -> str:
        org = self.org
        calls = [c for st in self.steps for c in st["ai_calls"]]
        by_route = Counter(c["route"] for c in calls)
        lines = [f"# Trial run, {datetime.now(IST):%a %d %b %Y, %H:%M} IST", "",
                 f"- Steps: {len(self.steps)}, failed: {sum(1 for st in self.steps if st['error'])}",
                 f"- AI calls answered: {len(calls)} ({', '.join(f'{k} {v}' for k, v in by_route.most_common())})",
                 f"- AI calls with no model available: {len(org.router.queue)}",
                 f"- Claude lane jobs done: {sum(1 for j in self.lane_done if 'error' not in j)}, "
                 f"still waiting: {len(org.lane.queued())}",
                 f"- Emails captured (not sent): {len(MemorySMTP.sent)}", ""]
        for st in self.steps:
            lines += [f"## {st['title']}", "", f"{st['seconds']}s · AI: " +
                      (", ".join(f"{k} x{v}" for k, v in Counter(f"{c['capability']} on {c['route']}"
                                                                 for c in st["ai_calls"]).items()) or "none"), ""]
            if st["error"]:
                lines += ["**Failed:**", "```", st["error"].strip(), "```", ""]
            for to, text, buttons in st["messages"]:
                who = {FOUNDER: "to founder", LEAD: "to social lead"}.get(to, f"to {to}")
                lines += [f"**{who}:**", "", "> " + text.strip().replace("\n", "\n> ")]
                if buttons:
                    lines.append("> [" + "] [".join(t for _, t in buttons) + "]")
                lines.append("")
            said = "\n".join(t for _, t, _ in st["messages"])
            for n in st["notes"]:
                if n and not isinstance(n, (list, tuple)) and str(n) not in said:
                    lines += [f"- {str(n)[:1500]}"]
            lines.append("")
        lines += ["## Claude lane jobs", ""]
        for j in self.lane_done:
            lines += [f"### {j['kind']} ({j['seconds']}s)", ""]
            lines += ([f"**Failed:** {j['error']}"] if "error" in j else ["```", j["result"][:4000], "```"]) + [""]
        for j in org.lane.queued():
            lines.append(f"- waiting: {j.kind}")
        lines += ["", "## Drafts and who wrote them", "", "| Status | Kind | Written by | Start of draft |",
                  "| --- | --- | --- | --- |"]
        for r in org.desk.requests.values():
            first = " ".join(r.draft.split())[:110].replace("|", "/")
            lines.append(f"| {r.status.value} | {r.action.kind} | {r.drafted_by} | {first} |")
        lines += ["", "## Emails captured (nothing was sent)", ""]
        for m in MemorySMTP.sent[:12]:
            body = m.get_body(("plain",))
            lines += [f"**To {m['To']}: {m['Subject']}**", "", "```",
                      (body.get_content() if body else "")[:1200].strip(), "```", ""]
        lines += ["## Jobs handed to people", ""]
        lines += [f"- {h.title}: {h.why}" for h in org.handoffs.active()] or ["- none"]
        problems = org.scheduler.errors + org.outreach.errors + getattr(org, "delivery_errors", [])
        problems += [f"{t.capability} ({t.sensitivity.value}): {t.reason}" for t in org.router.queue]
        lines += ["", "## Problems", ""] + ([f"- {p}" for p in problems] or ["- none"])
        return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--no-claude", action="store_true", help="free models only; list Claude lane jobs")
    p.add_argument("--lane-jobs", type=int, default=12, help="most Claude lane jobs to run (default 12)")
    p.add_argument("--out", default=os.path.join("data", "trial"))
    args = p.parse_args(argv)

    from app.envfile import load_env_file
    load_env_file()
    stamp = datetime.now(IST).strftime("%Y%m%d-%H%M%S")
    out = os.path.join(args.out, stamp)
    os.makedirs(out, exist_ok=True)
    env = trial_environment(dict(os.environ), os.path.join(out, "aos.db"))
    for k in NEVER:                       # Settings and adapters also read os.environ
        os.environ.pop(k, None)
    os.environ.update({k: v for k, v in env.items() if k in TRIAL_ENV or k == "AOS_DB_PATH"})

    runner = None
    if not args.no_claude:
        claude = shutil.which("claude")
        if claude is None:
            print("Claude Code (claude) is not on PATH: running with free models only.")
        else:
            runner = claude_code_runner(claude)
    keys = [k for k in ("GROQ_API_KEY", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN", "OPENROUTER_API_KEY",
                        "FREELLMAPI_KEY") if env.get(k)]
    print(f"Trial run -> {out}\n  AI keys: {', '.join(keys) or 'none'}; Claude lane: "
          f"{'your Claude Code' if runner else 'off'}")
    trial = Trial(env, lane_runner=runner, lane_jobs=args.lane_jobs)
    trial.run()
    path = os.path.join(out, "report.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(trial.report())
    posts = [r for r in trial.org.desk.requests.values() if r.action.kind == "post"]
    print(f"\nReport: {path}")
    print(f"Posts drafted: {len(posts)} ({', '.join(sorted({r.drafted_by for r in posts})) or 'none'}); "
          f"emails captured: {len(MemorySMTP.sent)}; Claude lane jobs done: "
          f"{sum(1 for j in trial.lane_done if 'error' not in j)}")
    return 1 if any(st["error"] for st in trial.steps) else 0


if __name__ == "__main__":
    sys.exit(main())
