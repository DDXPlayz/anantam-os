"""Daily brief (Workflow 11). Built from queries; one model call polishes it when a route is free;
otherwise this deterministic template is sent and says so. It never contains a programme task list."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class BriefData:
    day: date
    decisions: list[str] = field(default_factory=list)        # one-tap cards waiting
    deadlines: list[str] = field(default_factory=list)        # external: applications, replies owed
    published: list[str] = field(default_factory=list)        # posts that went out
    moved: list[str] = field(default_factory=list)            # replies, new opportunities, verified records
    recommendation: str | None = None
    worry: str | None = None
    system_mode: str = "Full"
    queued_jobs: int = 0


def compose(d: BriefData, *, model_available: bool) -> str:
    lines = [f"Brief for {d.day:%a %d %b}"]

    def section(title: str, items: list[str], empty: str) -> None:
        lines.append("")
        lines.append(title)
        lines.extend(f"- {i}" for i in items) if items else lines.append(f"- {empty}")

    section("Decisions for you", d.decisions, "none today")
    section("Deadlines and your jobs", d.deadlines, "none in the next 72 hours")
    section("Published", d.published, "nothing new")
    section("What moved", d.moved, "quiet day")
    if d.recommendation:
        lines += ["", f"Recommendation: {d.recommendation}"]
    if d.worry:
        lines += ["", f"One worry: {d.worry}"]
    mode = f"System: {d.system_mode}"
    if d.queued_jobs:
        mode += f" ({d.queued_jobs} AI jobs queued for tonight)"
    lines += ["", mode]
    if not model_available:
        lines.append("(Template brief: no AI route was free this morning.)")
    return "\n".join(lines)
