"""Results as numbers (ADR-0031): what actually happened after Arthur's work, kept in the journal so a restart keeps it.

- posts: per-post performance read by the analyst (reach, likes, comments, saves, shares, type, hour, caption length,
  hashtag count);
- the analyst's latest report and best posting hour;
- email funnels per campaign and per mandate (department), snapshotted each week: sent, opened (only if known: we
  don't track opens), replied, positive replies, meetings, won;
- opportunity outcomes: applied, shortlisted, won, lost (the founder says which);
- goal outcomes: what the goal set out to do against the results measured in the 2 to 4 weeks after it.

The weekly "what's working" digest compares simple groups by arithmetic, says how many each group holds, and flags a
difference only when both groups are big enough and the gap is large (the thresholds are below and in the ADR).
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from statistics import median

IST = timezone(timedelta(hours=5, minutes=30))
MIN_GROUP = 5             # posts in each group before a difference counts
MIN_LIFT = 1.25           # the better group's median reach at least 25% above the other's
MIN_SENT = 20             # emails sent in each group before reply rates are compared
MIN_RATE_RATIO = 1.5      # and the better rate at least 1.5x the other
MIN_RATE_GAP = 0.05       # and at least 5 percentage points apart
LOOKBACK = timedelta(days=90)
POSITIVE = ("interested", "wants_call")
OUTCOMES = ("applied", "shortlisted", "won", "lost")
HASHTAG = re.compile(r"#\w+")
KIND_WORD = {"CAROUSEL_ALBUM": "carousels", "IMAGE": "photos", "VIDEO": "reels", "REELS": "reels"}


def _iso(d: datetime | date | str) -> str:
    return d if isinstance(d, str) else d.isoformat()


def _day(v: str) -> date:
    return date.fromisoformat(v[:10])


@dataclass
class Results:
    posts: dict[str, dict] = field(default_factory=dict)            # post id -> its numbers
    analyst: dict = field(default_factory=dict)                     # report, best_hour, at
    funnels: dict[str, list[dict]] = field(default_factory=dict)    # "campaign:<id>" / "mandate:<dept>" -> weekly
    opportunities: dict[str, dict] = field(default_factory=dict)    # opportunity id -> name, outcome, history
    goals: dict[str, dict] = field(default_factory=dict)            # goal id -> aim, dates, summary
    digest: dict = field(default_factory=dict)                      # text, flags, at

    # -- persistence -------------------------------------------------------------------------
    def to_dict(self) -> dict:
        return {"posts": self.posts, "analyst": self.analyst, "funnels": self.funnels,
                "opportunities": self.opportunities, "goals": self.goals, "digest": self.digest}

    @classmethod
    def from_dict(cls, d: dict) -> Results:
        return cls(posts=dict(d.get("posts", {})), analyst=dict(d.get("analyst", {})),
                   funnels={k: list(v) for k, v in d.get("funnels", {}).items()},
                   opportunities=dict(d.get("opportunities", {})), goals=dict(d.get("goals", {})),
                   digest=dict(d.get("digest", {})))

    # -- writes ------------------------------------------------------------------------------
    def record_posts(self, posts: Iterable, channel: str = "instagram") -> int:
        """The analyst's PostStats, newest numbers win (reach keeps growing for a few days)."""
        n = 0
        for p in posts:
            ts = p.timestamp if p.timestamp.tzinfo else p.timestamp.replace(tzinfo=timezone.utc)
            self.posts[f"{channel}:{p.id}"] = {
                "channel": channel, "type": p.media_type, "posted_at": ts.isoformat(),
                "hour": ts.astimezone(IST).hour, "reach": int(p.reach), "likes": int(p.likes),
                "comments": int(p.comments), "saves": int(p.saves), "shares": int(p.shares),
                "caption_length": len(p.caption or ""), "hashtags": len(HASHTAG.findall(p.caption or ""))}
            n += 1
        if len(self.posts) > 500:                         # the newest 500 posts are plenty to compare
            for k in sorted(self.posts, key=lambda k: self.posts[k]["posted_at"])[:-500]:
                del self.posts[k]
        return n

    def set_analyst(self, report: str, best_hour: int | None, at: datetime) -> None:
        self.analyst = {"report": report, "best_hour": best_hour if best_hour is not None
                        else self.analyst.get("best_hour"), "at": at.isoformat()}

    def record_funnel(self, key: str, label: str, counts: dict, on: date) -> None:
        rows = self.funnels.setdefault(key, [])
        row = {"on": on.isoformat(), "label": label, **{k: counts.get(k) for k in
                                                         ("sent", "opened", "replied", "positive", "meetings", "won")}}
        if rows and rows[-1]["on"] == row["on"]:
            rows[-1] = row
        else:
            rows.append(row)
        del rows[:-26]                                    # half a year of weeks

    def record_opportunity(self, oid: str, name: str, outcome: str, on: date) -> None:
        o = self.opportunities.setdefault(oid, {"name": name, "outcome": "", "history": []})
        o["name"], o["outcome"] = name, outcome
        if not o["history"] or o["history"][-1][0] != outcome:
            o["history"].append([outcome, on.isoformat()])

    # -- reads -------------------------------------------------------------------------------
    def recent_posts(self, now: datetime, within: timedelta = LOOKBACK) -> list[dict]:
        return [p for p in self.posts.values() if p.get("reach") and now - datetime.fromisoformat(p["posted_at"])
                <= within]

    def measure(self, leads: Iterable, start: datetime, end: datetime) -> dict:
        """Results (not our activity) between two moments: posts and their reach, replies, meetings, wins."""
        a, b = start.date(), end.date()
        posts = [p for p in self.posts.values() if start <= datetime.fromisoformat(p["posted_at"]) < end]
        out = {"posts": len(posts), "reach": sum(p["reach"] for p in posts),
               "median reach": int(median([p["reach"] for p in posts])) if posts else 0,
               "emails sent": 0, "replies": 0, "positive replies": 0, "meetings": 0, "won": 0,
               "opportunities won": 0, "shortlisted": 0}
        for ld in leads:
            for t in ld.touches:
                on = t.get("on")
                if not on or not a <= _day(on) < b:
                    continue
                if t["kind"] == "email":
                    out["emails sent"] += 1
                elif t["kind"] == "reply":
                    out["replies"] += 1
                    out["positive replies"] += t.get("sorted") in POSITIVE
                elif t["kind"] == "won":
                    out["won"] += 1
            if ld.meeting_at and a <= _day(ld.meeting_at) < b:
                out["meetings"] += 1
        for o in self.opportunities.values():
            for outcome, on in o.get("history", []):
                if a <= _day(on) < b:
                    out["opportunities won"] += outcome == "won"
                    out["shortlisted"] += outcome == "shortlisted"
        return out


def funnels_from(outreach) -> dict[str, tuple[str, dict]]:
    """Per campaign and per mandate (department): sent, opened (unknown: None), replied, positive, meetings, won."""
    groups: dict[str, tuple[str, list]] = {}
    names = {c.id: c.name for c in outreach.campaigns.values()}
    for ld in outreach.leads.values():
        if ld.campaign_id:
            label = names.get(ld.campaign_id, ld.campaign_id)
            groups.setdefault(f"campaign:{ld.campaign_id}", (label, []))[1].append(ld)
        dept = outreach.department_of(ld) or "other"
        groups.setdefault(f"mandate:{dept}", (dept, []))[1].append(ld)
    out = {}
    for key, (label, leads) in groups.items():
        out[key] = (label, {"sent": sum(1 for ld in leads if any(t["kind"] == "email" for t in ld.touches)),
                            "opened": None,
                            "replied": sum(1 for ld in leads if ld.reply_kind),
                            "positive": sum(1 for ld in leads if ld.reply_kind in POSITIVE or ld.promising),
                            "meetings": sum(1 for ld in leads if ld.meeting_at or ld.stage.value == "meeting"),
                            "won": sum(1 for ld in leads if ld.stage.value == "won")})
    return out


# -- the "what's working" digest -------------------------------------------------------------
def _hour_band(h: int) -> str:
    return ("morning (5-11)" if 5 <= h < 11 else "midday (11-15)" if h < 15 else "afternoon (15-18)" if h < 18
            else "evening (18-23)" if h < 23 else "night")


def _length_band(n: int) -> str:
    return "short captions (under 100 characters)" if n < 100 else (
        "medium captions (100-300)" if n <= 300 else "long captions (over 300)")


def _tag_band(n: int) -> str:
    return "0-2 hashtags" if n <= 2 else ("3-5 hashtags" if n <= 5 else "6 or more hashtags")


def compare_reach(groups: dict[str, list[int]], what: str) -> tuple[str, str | None]:
    """One line with every group's median reach and size; a flag only past the thresholds."""
    have = {k: v for k, v in groups.items() if v}
    if not have:
        return "", None
    meds = {k: median(v) for k, v in have.items()}
    line = f"- {what}: " + "; ".join(f"{k} median reach {meds[k]:.0f} (n={len(have[k])})"
                                     for k in sorted(meds, key=lambda k: -meds[k]))
    big = {k: m for k, m in meds.items() if len(have[k]) >= MIN_GROUP}
    if len(big) < 2:
        return line + f" (not enough to compare: {MIN_GROUP} posts per group needed)", None
    top, low = max(big, key=big.get), min(big, key=big.get)
    if big[low] and big[top] / big[low] >= MIN_LIFT:
        return line, (f"{top[0].upper()}{top[1:]} reach {big[top] / big[low]:.1f}x more than {low} "
                      f"(median {big[top]:.0f} vs {big[low]:.0f}; n={len(have[top])} and {len(have[low])})")
    return line + " (no clear difference)", None


def compare_rates(groups: dict[str, list[tuple[bool, bool]]], what: str) -> tuple[str, str | None]:
    """Reply rates per group: (replied, positive) per lead that was emailed."""
    have = {k: v for k, v in groups.items() if v}
    if not have:
        return "", None
    rate = {k: sum(r for r, _ in v) / len(v) for k, v in have.items()}
    line = f"- {what}: " + "; ".join(f"{k} {rate[k]:.0%} replied, {sum(p for _, p in have[k])} positive "
                                     f"(n={len(have[k])})" for k in sorted(rate, key=lambda k: -rate[k]))
    big = {k: r for k, r in rate.items() if len(have[k]) >= MIN_SENT}
    if len(big) < 2:
        return line + f" (not enough to compare: {MIN_SENT} emails per group needed)", None
    top, low = max(big, key=big.get), min(big, key=big.get)
    if big[top] - big[low] >= MIN_RATE_GAP and (big[low] == 0 or big[top] / big[low] >= MIN_RATE_RATIO):
        return line, (f"{top} reply more often than {low} ({big[top]:.0%} vs {big[low]:.0%}; "
                      f"n={len(have[top])} and {len(have[low])})")
    return line + " (no clear difference)", None


def whats_working(results: Results, leads: Iterable, campaign_names: dict[str, str], now: datetime) -> dict:
    """The weekly digest: {"text", "flags": [{"about": "posts" or "replies", "text"}], "at"}. Numbers only; a flag
    needs enough data on both sides."""
    posts = results.recent_posts(now)
    lines, flags = [f"What's working (last {LOOKBACK.days} days, by arithmetic)"], []
    for what, key in (("Post type", lambda p: KIND_WORD.get(p["type"], p["type"].lower())),
                      ("Time of day", lambda p: _hour_band(p["hour"])),
                      ("Caption length", lambda p: _length_band(p["caption_length"])),
                      ("Hashtags", lambda p: _tag_band(p["hashtags"]))):
        groups: dict[str, list[int]] = {}
        for p in posts:
            groups.setdefault(key(p), []).append(p["reach"])
        line, flag = compare_reach(groups, what)
        if line:
            lines.append(line)
        if flag:
            flags.append({"about": "posts", "text": flag})
    if results.analyst.get("best_hour") is not None:
        lines.append(f"- Best posting hour so far (analyst): {results.analyst['best_hour']}:00 India time")
    audiences: dict[str, list[tuple[bool, bool]]] = {}
    templates: dict[str, list[tuple[bool, bool]]] = {}
    for ld in leads:
        if not any(t["kind"] == "email" for t in ld.touches):
            continue
        row = (bool(ld.reply_kind), ld.reply_kind in POSITIVE or bool(ld.promising))
        audiences.setdefault(f"{ld.kind} contacts", []).append(row)
        if ld.campaign_id:
            templates.setdefault(f'"{campaign_names.get(ld.campaign_id, ld.campaign_id)}"', []).append(row)
    for what, groups in (("Replies by audience", audiences), ("Replies by campaign email", templates)):
        line, flag = compare_rates(groups, what)
        if line:
            lines.append(line)
        if flag:
            flags.append({"about": "replies", "text": flag})
    won = [o["name"] for o in results.opportunities.values() if o.get("outcome") == "won"]
    tried = [o for o in results.opportunities.values() if o.get("outcome")]
    if tried:
        lines.append(f"- Opportunities: {len(tried)} with an outcome, {len(won)} won"
                     + (f" ({', '.join(won[:3])})" if won else ""))
    if len(lines) == 1:
        lines.append("- Nothing measured yet: connect Instagram and send a campaign, and numbers appear here.")
    lines.append(f"Flagged only when both groups have enough data ({MIN_GROUP} posts or {MIN_SENT} emails each) and "
                 f"the gap is large (posts {MIN_LIFT:.2f}x; replies {MIN_RATE_RATIO:.1f}x and "
                 f"{MIN_RATE_GAP:.0%} points).")
    if flags:
        lines += ["", "Worth acting on:", *[f"- {f['text']}" for f in flags]]
    return {"text": "\n".join(lines), "flags": flags, "at": now.isoformat()}


# -- goal outcomes ---------------------------------------------------------------------------
FOLLOW = (timedelta(days=14), timedelta(days=28))


def _said(m: dict) -> str:
    bits = [f"{m['replies']} repl{'y' if m['replies'] == 1 else 'ies'} ({m['positive replies']} positive)",
            f"{m['meetings']} meeting{'s' if m['meetings'] != 1 else ''}", f"{m['won']} won"]
    if m["posts"]:
        bits.append(f"{m['posts']} post{'s' if m['posts'] != 1 else ''}, median reach {m['median reach']}")
    if m["opportunities won"] or m["shortlisted"]:
        bits.append(f"opportunities: {m['shortlisted']} shortlisted, {m['opportunities won']} won")
    return ", ".join(bits)


def goal_outcome(g: dict, results: Results, leads: list, now: datetime) -> str | None:
    """From the goal's start to 2-4 weeks after it finished, against the same length of time before it started.
    None until two weeks have passed since it finished."""
    started, done = datetime.fromisoformat(g["started"]), datetime.fromisoformat(g["done"])
    if now - done < FOLLOW[0]:
        return None
    end = min(now, done + FOLLOW[1])
    after = results.measure(leads, started, end)
    before = results.measure(leads, started - (end - started), started)
    weeks = max(1, round((end - done).days / 7))
    if not any(v for k, v in after.items() if k != "median reach") and not any(before.values()):
        said = "no results recorded yet (no reach numbers or replies to compare)"
    else:
        said = f"{_said(after)}; in the same length of time before: {_said(before)}"
    aim = g.get("aim") or g.get("title", "")
    return (f"{g.get('id', '')} \"{g.get('title', '')}\" (set out to: {aim[:140]}). From its start to {weeks} "
            f"week{'s' if weeks != 1 else ''} after it finished: {said}.")
