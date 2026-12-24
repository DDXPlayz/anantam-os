"""Posts the founder asks for: "make a post about our robotics workshop at Sector 15".

The social department writes the whole post (caption, cover title and subtitle), makes a brand-coloured cover
graphic, and puts it on the approval card. With the design pipeline installed, the Social Studio draws the
picture instead, so the post can be changed there like any other. Claude writes it when the Claude lane is set
up (the founder's rule: Claude writes what carries the brand); otherwise a free model writes it at once. Nothing
is posted until someone approves it, and with no accounts connected an approved post becomes a guided job, as
every post does.

  make a post about <topic>             also: create / write / draft a post about ..., post about ...
  make a linkedin post about <topic>    (instagram by default; linkedin and x when asked)
"""
from __future__ import annotations

import os
import re
import secrets
from datetime import datetime, time, timedelta, timezone

from app.core.facts import ClaimLevel, Sensitivity
from app.departments.social import NUMBER, parse_sections
from app.departments.track_record import MARK as PAST_WORK
from app.gate.outbound import OutboundAction
from app.media.cover import BrandKit, make_announcement
from app.router.policy import CallResult, Priority
from app.studio.service import StudioError, short_headline
from app.workflows.scheduler import Job

ASK = re.compile(r"^\s*(?:(?:arthur|hey arthur)[,:]?\s+)?(?:please\s+|can you\s+|could you\s+)?"
                 r"(?:(?:make|create|write|draft|do|prepare)\s+(?:me\s+)?(?:an?\s+)?)?"
                 r"(?P<channel>instagram|insta|linkedin|x|twitter|social(?: media)?)?\s*post\s+"
                 r"(?:about|on|for|announcing)\s+(?P<topic>.{6,})$", re.I)
CHANNEL = {"insta": "instagram", "instagram": "instagram", "linkedin": "linkedin", "x": "x", "twitter": "x"}

WRITE = """Write one {channel} post for {org} about the topic the founder gave, in the voice and rules below.
Use ONLY the topic and the verified context. Do not invent numbers, names, schools, dates, quotes or outcomes;
numbers may appear only if they are in the topic or the context.
{rules}

Reply in exactly this format:
POST:
<the post>
COVER:
<a cover title, at most 6 words>
SUBTITLE:
<one short line under the title, at most 8 words>"""


def allowed_numbers(*texts: str) -> set[int]:
    out = set()
    for t in texts:
        out |= {int(n.replace(",", "")) for n in NUMBER.findall(t or "")}
    return out


def attach_post_requests(org, env: dict[str, str], context) -> None:
    kit = BrandKit.from_env(env)
    pending: dict[str, dict] = {}         # request id -> {"topic", "channel", "by", "job"}
    requests: dict[str, dict] = {}        # every request, with what became of it: {"open", "request", "error"}
    if org.journal is not None:
        for d in org.journal.records("post_request"):
            requests[d["id"]] = d
            if d.get("open"):
                pending[d["id"]] = d
    org.post_requests = requests
    org.savers.append(lambda journal: [journal.put_record("post_request", rid, p) for rid, p in pending.items()])

    def fallback(topic: str, channel: str) -> tuple[str, str, str]:
        clean = topic.strip().rstrip(".")
        if channel == "linkedin":
            text = (f"{clean[0].upper() + clean[1:]}.\n\nAt {org.settings.org_name}, students learn engineering by "
                    "making: sketch it, build it, test it, improve it.\n\nIf your organisation supports "
                    f"work like this, we'd love to connect.\n\n{org.settings.hashtags}")
        elif channel == "x":
            text = (f"{clean[0].upper() + clean[1:]}. Learning by making, with {org.settings.org_name}. "
                    f"{org.settings.hashtags.split()[0]}")
        else:
            text = (f"{clean[0].upper() + clean[1:]}! At {org.settings.org_name}, every session is about learning "
                    f"by making: sketch it, build it, test it, improve it.\n\n{org.settings.hashtags}")
        cover = short_headline(clean)
        return text[:270] if channel == "x" else text, cover[0].upper() + cover[1:], org.settings.org_name

    def parse(result: str, topic: str, channel: str, ctx: str) -> tuple[str, str, str, dict] | None:
        """(post, cover title, subtitle, past facts it relies on), or None when it can't be used."""
        parts = parse_sections(re.sub(r"^(POST|SUBTITLE):", lambda m: {"POST": "INSTAGRAM:",
                                                                         "SUBTITLE": "X:"}[m.group(1)],
                                      result or "", flags=re.M))
        text, cover, sub = parts.get("instagram", ""), parts.get("cover", ""), parts.get("x", "")
        allowed = allowed_numbers(topic, ctx.split(PAST_WORK)[0])
        years = {n for n in allowed_numbers(text, cover, sub) if 1990 <= n <= 2100}
        backed, claims = org.track_record.cite(f"{text}\n{cover}\n{sub}", allowed | years)
        if not text or not backed:
            return None
        if channel == "x" and len(text) > 270:
            return None
        return text.strip(), (cover.strip().strip('"')[:60] or fallback(topic, channel)[1]), \
            (sub.strip().strip('"')[:80] or org.settings.org_name), claims

    def shorten(topic: str) -> str:
        return topic if len(topic) <= 60 else topic[:60].rsplit(" ", 1)[0] + "…"

    def close(rid: str, **what) -> None:
        p = pending.pop(rid)
        p.update(open=False, **what)
        if org.journal is not None:
            org.journal.put_record("post_request", rid, p)

    def finish(rid: str, text: str, cover: str, subtitle: str, claims: dict, source: str, *,
               plain: bool = False) -> str:
        p = pending.get(rid)
        if p is None or (p.get("draft") and not plain):
            return "That post request has already been handled."
        studio = getattr(org, "studio", None)
        if studio is not None and studio.pipeline.installed and not plain:
            p["words"] = [text, cover, subtitle, {k: int(v) for k, v in claims.items()}, source]
            try:
                p["draft"] = studio.from_chat(p.get("by") or org.founders()[0], rid, p)["id"]
                org.save_state()
                return (f"The {p['channel']} post about {shorten(p['topic'])} is written. The design pipeline is "
                        "drawing it now, and it comes to you for approval in a moment. It is in the Social Studio too.")
            except StudioError as exc:
                org.media_errors.append(f"post drawing: {exc}")
        media = []
        out = os.path.join(str(org.media.root), "safe", f"post-{rid}.jpg") if getattr(org, "media", None) else None
        if out:
            try:
                make_announcement(cover, subtitle, out, kit)
                media = [org.media.add_cover(out, None).id]
            except (OSError, ValueError) as exc:
                org.media_errors.append(f"post graphic: {exc}")
        res = org.desk.submit(OutboundAction("post", p["channel"], tier=2, fact_claims=claims), text,
                              f"ai:social ({source})", media=media)
        if res.request is None:
            close(rid, error="the safety gate stopped it: " + "; ".join(res.decision.reasons))
            return "The draft was stopped by the gate: " + "; ".join(res.decision.reasons)
        close(rid, request=res.request.id)
        org.notify_card(res.request, res.notify)
        org.save_state()
        return f"The {p['channel']} post about {shorten(p['topic'])} is ready for approval."

    def drawn(rid: str, *, request: str = "", error: str = "") -> None:
        """The studio is done with it: it is on the approval desk, or it could not be drawn and gets a plain cover."""
        p = pending.get(rid)
        if p is None:
            return
        if request:
            close(rid, request=request)
            said = f"The {p['channel']} post about {shorten(p['topic'])} is ready for approval."
        elif "deleted" in error:
            close(rid, error=error)
            org.save_state()
            return
        else:
            org.media_errors.append(f"post drawing: {error}")
            said = finish_plain(rid)
        org.save_state()
        org.message(p.get("by") or org.founders()[0], said)
        org.deliver()

    def finish_plain(rid: str) -> str:
        text, cover, subtitle, claims, source = pending[rid]["words"]
        return finish(rid, text, cover, subtitle, {k: ClaimLevel(v) for k, v in claims.items()}, source, plain=True)
    org.post_drawn = drawn

    def write_now(rid: str) -> str:
        p = pending[rid]
        ctx = context()
        if org.router is not None:
            res = org.router.call("draft", Sensitivity.INTERNAL, {"messages": [
                {"role": "system", "content": WRITE.format(channel=p["channel"], org=org.settings.org_name,
                                                           rules=org.social.prompt_for(p["channel"]))},
                {"role": "user", "content": f"TOPIC (from the founder): {p['topic']}\n\nCONTEXT:\n{ctx}"}],
                "max_tokens": 600}, priority=Priority.INTERACTIVE)
            if isinstance(res, CallResult) and isinstance(res.output, str):
                got = parse(res.output, p["topic"], p["channel"], ctx)
                if got is not None:
                    return finish(rid, *got, f"model:{res.route}")
                org.social.log.append({"subject": f"request:{rid}", "rejected": res.route,
                                       "reason": "unusable or ungrounded"})
        return finish(rid, *fallback(p["topic"], p["channel"]), {}, "template")

    def on_written(job) -> None:
        m = re.search(r"^REQUEST: (\w+)", job.context, re.M)
        rid = m.group(1) if m else None
        if rid not in pending:
            return
        got = parse(job.result or "", pending[rid]["topic"], pending[rid]["channel"], job.context)
        if got is None:
            org.social.log.append({"subject": f"request:{rid}", "rejected": "claude", "reason": "unusable"})
            reply = write_now(rid)
        else:
            reply = finish(rid, *got, "claude")
        org.message(requests[rid].get("by") or org.founders()[0], reply)
        org.deliver()
    org.lane.on_result("social.post", on_written)

    def request_post(person: str, topic: str, channel: str = "instagram") -> str:
        return start_post(person, topic, channel)[1]

    def start_post(person: str, topic: str, channel: str = "instagram") -> tuple[str, str]:
        """(request id, what to tell the person)."""
        rid = secrets.token_hex(4)
        pending[rid] = requests[rid] = {"id": rid, "topic": topic.strip(), "channel": channel, "by": person,
                                         "open": True, "at": datetime.now(timezone.utc).isoformat()}
        if org.social.lane is None:
            return rid, write_now(rid)
        ctx = context()
        job = org.lane.submit("social.post", WRITE.format(channel=channel, org=org.settings.org_name,
                                                          rules=org.social.prompt_for(channel)),
                              f"REQUEST: {rid}\nTOPIC (from the founder): {topic.strip()}\n\nCONTEXT:\n{ctx}",
                              Sensitivity.INTERNAL)
        pending[rid]["job"] = job.id
        org.save_state()
        return rid, (f"On it. The {channel} post is queued for Claude, who writes it the next time the Claude "
                     f"lane runs "
                "on your PC. If that hasn't happened within 6 hours, a free model writes it instead. Either way "
                "you'll get the caption and cover to approve. Nothing is posted without your yes.")
    org.request_post, org.start_post = request_post, start_post

    def expire(now) -> int:
        """Claude didn't get to it within 6 hours (PC off): a free model writes it so it isn't lost."""
        n = 0
        for rid, p in list(pending.items()):
            if (now - datetime.fromisoformat(p["at"])).total_seconds() > 6 * 3600:
                job = org.lane.jobs.get(p.get("job", ""))
                if job is not None and job.status.value != "done":
                    from app.workflows.lane import JobStatus
                    job.status, job.result = JobStatus.DONE, "(timed out: written by a free model instead)"
                org.message(p["by"], finish_plain(rid) if p.get("words") else write_now(rid))
                n += 1
        if n:
            org.deliver()
        return n
    org.scheduler.add(Job("post_request_timeout", time(0, 0), expire, every=timedelta(minutes=30)))

    def handler(person: str, msg, text: str) -> str | None:
        m = ASK.match(text or "")
        if m is None:
            return None
        if not (org.access.can(person, "posts.approve_routine") or org.access.can(person, "decisions.founder")):
            return None
        channel = CHANNEL.get((m.group("channel") or "instagram").lower(), "instagram")
        from app.pa.intents import Intent
        topic = m.group("topic").strip().rstrip(".!")
        return org.begin_work(Intent("social.post", f"{channel.capitalize()} post: {topic}",
                                     {"topic": topic, "channel": channel}), person)
    org.dispatcher.handlers.insert(0, handler)

