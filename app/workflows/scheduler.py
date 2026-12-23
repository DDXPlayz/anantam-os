"""Timed jobs: the morning brief, post-activity reminders, the weekly report.

`tick(now)` runs whatever is due; the server calls it every minute. Each job runs at most once per
local day (or week), and the last run is saved, so a restart never sends a brief twice.
Times are in India time and deliberately off the hour.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
CATCH_UP_DAYS = 3        # a weekly job missed because the computer was off still runs within this many days


@dataclass
class Job:
    name: str
    at: time                                  # local India time
    run: Callable[[datetime], None]
    weekday: int | None = None                # 0 = Monday ... 6 = Sunday; None = daily
    every: timedelta | None = None            # interval job (e.g. inbox every 20 minutes); `at` is ignored


@dataclass
class Scheduler:
    jobs: list[Job] = field(default_factory=list)
    last_run: dict[str, str] = field(default_factory=dict)      # job name -> ISO local date
    errors: list[str] = field(default_factory=list)
    on_change: Callable[[dict[str, str]], None] | None = None   # persist last_run

    def add(self, job: Job) -> None:
        self.jobs.append(job)

    def _missed(self, job: Job, due: date, late: int) -> bool:
        """Was this week's run missed? Only when it ran before: a new installation doesn't catch up on the past."""
        last = self.last_run.get(job.name)
        return late <= CATCH_UP_DAYS and last is not None and date.fromisoformat(last) < due

    def tick(self, now: datetime) -> list[str]:
        local = now.astimezone(IST)
        today: date = local.date()
        ran = []
        for job in self.jobs:
            if job.every is not None:
                last = self.last_run.get(job.name)
                if last and now - datetime.fromisoformat(last) < job.every:
                    continue
                self.last_run[job.name] = now.isoformat()
                if self.on_change:
                    self.on_change(self.last_run)
                try:
                    job.run(now)
                    ran.append(job.name)
                except Exception as exc:  # one failing job must not stop the others
                    self.errors.append(f"{job.name}: {type(exc).__name__}: {exc}")
                continue
            late = (local.weekday() - job.weekday) % 7 if job.weekday is not None else 0
            if late and not self._missed(job, today - timedelta(days=late), late):
                continue
            if local.time() < job.at or self.last_run.get(job.name) == today.isoformat():
                continue
            self.last_run[job.name] = today.isoformat()       # mark first: a crash never repeats a send
            if self.on_change:
                self.on_change(self.last_run)
            try:
                job.run(now)
                ran.append(job.name)
            except Exception as exc:  # one failing job must not stop the others
                self.errors.append(f"{job.name}: {type(exc).__name__}: {exc}")
        return ran
