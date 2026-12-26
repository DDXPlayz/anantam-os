r"""Trial run: the real system doing a day of real work, with nothing leaving your PC.

    .venv\Scripts\python -m app.trial                 free AI keys from .env + your Claude Code for the Claude lane
    .venv\Scripts\python -m app.trial --no-claude     free models only: they do the lane jobs that need no web
                                                      research (labelled); research jobs are listed, not done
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
         "BUFFER_API_KEY", "OUTREACH_MAILBOXES", "FOUNDER_EMAIL", "TRACK_RECORD_PATH", "PUBLIC_BASE_URL", "LANE_TOKEN")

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

def claude_code_runner(max_calls: int):
    """Lane jobs through the Claude Agent SDK on the founder's own plan (app/router/claude_lane_sdk.py)."""
    from app.router.claude_lane_sdk import Budget, lane_runner
    return lane_runner(Budget(max_calls=max_calls))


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
        from app.workflows.lane_worker import LaneWorker
        self.worker = LaneWorker(self.org.lane, router, lane_runner, mode="auto" if lane_runner else "free")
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

    def critic(self) -> str:
        """Asked directly: its monthly job only acts in the first week of a month, and a trial runs on any day."""
        self.org.critic.request()
        self.org.deliver()
        return "asked for its monthly notes"

    def run_lane(self) -> int:
        """Lane jobs the way the server's lane worker does them: Claude first; without Claude (or at its
        limit) a free model does the jobs that need no web research, labelled as such."""
        done = 0
        while self.lane_budget > 0:
            job = self.worker.claim()
            if job is None:
                break
            self.lane_budget -= 1
            t0 = time.monotonic()
            text, by = self.worker.work(job)
            ok = self.worker.finish(job, text, by, time.monotonic() - t0)
            entry = {"kind": job.kind, "seconds": round(time.monotonic() - t0), "by": by if ok else None}
            entry.update({"result": text} if ok else {"error": by})
            self.lane_done.append(entry)
            self.org.deliver()
            done += ok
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
        s("Weekly strategy, content plan, trends", lambda: [
            self.job(name, now) for name in ("strategy_weekly", "content_plan", "trend_scout")])
        s("Critic", self.critic)
        s(f"Claude lane (Claude, or a free model where allowed; up to {self.lane_budget} jobs)",
          lambda: f"{self.run_lane()} jobs done")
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
        s("Evening PR story, grid profile, and the lane status", lambda: [
            self.job("pr_story", now), self.job("grid_refresh", now), f"{self.run_lane()} jobs done",
            *self.approve_all(), self.say("pr status"), self.say("lane status")])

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

    # what each department really did
    def department_checks(self) -> list[tuple[str, str, str]]:
        """One line per department: WORKS (real AI output), TEMPLATE (fallback text only), WAITING (its job is
        queued for Claude), or NOTHING. Built from what the organisation holds, not from what the trial expects."""
        org = self.org
        drafts = list(org.desk.requests.values())
        done = [j for j in org.lane.jobs.values() if j.status.value == "done" and j.result]
        queued = org.lane.queued()
        calls = org.router.log

        def lane_part(*kinds: str) -> tuple[str | None, str]:
            mine = [j for j in done if j.kind.startswith(kinds)]
            if mine:
                return "DONE", f"{len(mine)} lane job(s) by {', '.join(sorted({j.done_by or 'claude' for j in mine}))}"
            if any(j.kind.startswith(kinds) for j in queued):
                return "WAITING", "its job is queued for Claude: " + ", ".join(
                    sorted({j.kind for j in queued if j.kind.startswith(kinds)}))
            return None, "no lane job"

        def judged(kinds: tuple[str, ...], produced: int, what: str) -> tuple[str, str]:
            """WORKS only when the department turned the answer into something real."""
            st, detail = lane_part(*kinds)
            status = ("WORKS" if produced else "UNUSABLE ANSWER" if st == "DONE" else st or "NOTHING")
            return status, f"{produced} {what}; {detail}"

        def by_prefix(prefix: str) -> list[str]:
            return [r.drafted_by for r in drafts if r.drafted_by.startswith(prefix)]

        def check(name: str, fn) -> tuple[str, str, str]:
            try:
                status, detail = fn()
            except Exception as exc:  # a check must never break the report
                status, detail = "ERROR", f"{type(exc).__name__}: {exc}"
            return name, status, detail

        def pa():
            used = sorted({c["route"] for c in calls if c["capability"] in ("converse", "reason", "research")})
            return ("WORKS", f"answered with {', '.join(used)}") if used else ("TEMPLATE", "rules only, no model")

        def social():
            d = [x for x in by_prefix("ai:social (")]
            real = [x for x in d if "template" not in x]
            if real:
                return "WORKS", f"{len(d)} post draft(s): " + ", ".join(sorted(set(real)))
            return ("TEMPLATE", f"{len(d)} template draft(s)") if d else ("NOTHING", "no post drafts")

        def planner():
            st, detail = judged(("social.plan",), len(by_prefix("ai:social planner")), "planned post card(s)")
            why = sorted({r.split(": ", 1)[-1] for r in org.planner.rejected})
            if st == "UNUSABLE ANSWER" and why:
                st = "BLOCKED"
            return st, detail + (f"; skipped: {', '.join(why)}" if why else "")

        def pr():
            stories = getattr(org, "pr", None)
            real = [x for x in (stories.stories.values() if stories else []) if x.status in ("pending", "approved")]
            st, detail = judged(("pr.story",), len(real), "story card(s)")
            return st, detail + (f"; {stories.errors[-1]}" if stories and stories.errors and not real else "")

        def outreach():
            written = [c for c in org.outreach.campaigns.values() if c.subject]
            st, detail = judged(("outreach.campaign",), len(written), "campaign(s) written")
            return st, detail + f"; {len(MemorySMTP.sent)} email(s) captured"

        def partnerships():
            dept = org.partnerships
            asked = [c for c in org.outreach.campaigns.values() if c.department == "partnerships" and c.subject]
            st, detail = judged(("partnerships.brief",), len(dept.partners) + len(asked),
                                "partner(s) and pitch(es)")
            return st, detail + (f"; {dept.errors[-1]}" if dept.errors else "")

        def inbox():
            n = sum(1 for c in calls if c["capability"] == "classify")
            counts = org.outreach.pipeline_counts()
            return ("WORKS" if n else "TEMPLATE"), f"{n} email(s) sorted by a model; funnel {counts}"

        def growth():
            return judged(("growth.review",), len(getattr(org, "mandates", {})), "mandate(s) proposed")

        def leads():
            found = sum(1 for ld in org.outreach.leads.values() if str(getattr(ld, "source", "")).startswith("http"))
            return judged(("growth.leads",), found, "researched lead(s) with a source page")

        def opportunities():
            packs = sum(1 for o in org.opportunities.items.values() if o.status.value not in ("found", "suggested"))
            st, detail = judged(("opportunity",), len(org.opportunities.items), "opportunit(ies) found")
            return st, detail + f"; {packs} past the suggestion stage"

        def notes():
            n = sum(1 for c in calls if c["capability"] == "summarise")
            items = len(getattr(org, "backlog", {}))
            return ("WORKS" if n else "TEMPLATE"), f"{items} backlog item(s) routed; {n} model summary call(s)"

        def media():
            assets = list(org.media.assets.values())
            return ("WORKS" if assets else "NOTHING"), (f"{len(assets)} photo/video asset(s) made face-safe; "
                                                       f"{len(getattr(org, 'reel_queue', []))} reel(s) queued")

        def analyst():
            report = getattr(org, "latest_social_report", None)
            if report:
                return "WORKS", "weekly social report written"
            grid = getattr(org, "grid", None)
            return ("WORKS" if grid is not None and grid.looks else "NOTHING"), (
                "grid profile from approved photos" if grid is not None and grid.looks
                else "no Instagram account or approved photos to read yet")

        return [check("PA (A.R.T.H.U.R.)", pa), check("Social media", social), check("Content planner", planner),
                check("Trends", lambda: judged(("social.trends",), len(org.trends.items), "trend(s)")),
                check("PR and publicity", pr), check("Outreach (campaigns)", outreach),
                check("Partnerships", partnerships), check("Inbox sorting", inbox),
                check("Growth engine", growth), check("Lead research", leads),
                check("Opportunities", opportunities),
                check("Strategist", lambda: judged(("strategy",), len(by_prefix("ai:strategist"))
                                                   + len(getattr(org.developer, "cards", {})), "proposal(s)")),
                check("Critic", lambda: judged(("critic",), int(org.facts.current("org:anantam", "critique")
                                                                is not None), "critique recorded")),
                check("Meeting notes", notes), check("Media", media), check("Analyst", analyst),
                ("Developer", "BY DESIGN", "builds code in a development session (your Claude Code), never here")]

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
                 f"- Emails captured (not sent): {len(MemorySMTP.sent)}", "",
                 "## Departments", "", "| Department | Result | What it did |", "| --- | --- | --- |"]
        for name, status, detail in self.department_checks():
            lines.append(f"| {name} | {status} | {detail.replace('|', '/')} |")
        lines.append("")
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
            lines += [f"### {j['kind']} ({j['seconds']}s, {j.get('by') or 'not done'})", ""]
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
        from app.router.claude_lane_sdk import paid_credentials_present
        try:
            import claude_agent_sdk  # noqa: F401
            have = True
        except ImportError:
            have = shutil.which("claude") is not None
        if paid_credentials_present():
            print("ANTHROPIC_API_KEY/AUTH_TOKEN is set: the Claude lane stays off (it would bill the API).")
        elif not have:
            print("Neither claude-agent-sdk nor Claude Code is installed: running with free models only.")
        else:
            runner = claude_code_runner(args.lane_jobs)
    keys = [k for k in ("GROQ_API_KEY", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN", "OPENROUTER_API_KEY",
                        "FREELLMAPI_KEY") if env.get(k)]
    print(f"Trial run -> {out}\n  AI keys: {', '.join(keys) or 'none'}; Claude lane: "
          f"{'your Claude Code' if runner else 'off'}")
    trial = Trial(env, lane_runner=runner, lane_jobs=args.lane_jobs)
    trial.run()
    path = os.path.join(out, "report.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(trial.report())
    print("\nDepartments:")
    for name, status, detail in trial.department_checks():
        print(f"  {status:9} {name}: {detail[:110]}")
    posts = [r for r in trial.org.desk.requests.values() if r.action.kind == "post"]
    print(f"\nReport: {path}")
    print(f"Posts drafted: {len(posts)} ({', '.join(sorted({r.drafted_by for r in posts})) or 'none'}); "
          f"emails captured: {len(MemorySMTP.sent)}; Claude lane jobs done: "
          f"{sum(1 for j in trial.lane_done if 'error' not in j)}")
    return 1 if any(st["error"] for st in trial.steps) else 0


if __name__ == "__main__":
    sys.exit(main())
