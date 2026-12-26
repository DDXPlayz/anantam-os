"""Social analyst and page-look manager.

Analyst: reads our own Instagram stats through the official API and works out what performs, by arithmetic
(no AI needed, no guessing): reach, engagement rate, best format, best day and hour, week on week.
Page-look manager: measures the colour and brightness of the last 9 posts (the visible grid), scores how
cohesive it looks, and ranks new photos by how well they fit, so each post's cover keeps the page together.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import mean, pstdev

import cv2
import httpx
import numpy as np

from app.media.faces import read_image

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
IST = timezone(timedelta(hours=5, minutes=30))


@dataclass
class PostStats:
    id: str
    media_type: str                   # IMAGE, CAROUSEL_ALBUM, VIDEO / REELS
    timestamp: datetime
    likes: int = 0
    comments: int = 0
    reach: int = 0
    saves: int = 0
    shares: int = 0
    media_url: str | None = None
    caption: str = ""

    @property
    def interactions(self) -> int:
        return self.likes + self.comments + self.saves + self.shares

    @property
    def engagement(self) -> float:
        return self.interactions / self.reach if self.reach else 0.0


class InstagramReader:
    def __init__(self, user_id: str | None, token: str | None, *, client: httpx.Client | None = None,
                 login: str = "instagram") -> None:
        self.user_id, self.token = user_id, token
        self.host = "graph.facebook.com" if login == "facebook" else "graph.instagram.com"   # as when publishing
        self.version = os.environ.get("IG_GRAPH_VERSION", "v23.0")
        self._http = client

    @property
    def configured(self) -> bool:
        return bool(self.user_id and self.token)

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=30)
        return self._http

    def _get(self, path: str, params: dict) -> dict:
        r = self.http.get(f"https://{self.host}/{self.version}/{path}",
                          params={**params, "access_token": self.token})
        if r.status_code != 200:
            raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
        return r.json()

    def recent(self, limit: int = 25) -> list[PostStats]:
        if not self.configured:
            return []
        data = self._get(f"{self.user_id}/media", {"fields": "id,caption,media_type,media_url,thumbnail_url,"
                                                              "timestamp,like_count,comments_count", "limit": limit})
        posts = []
        for m in data.get("data", []):
            p = PostStats(m["id"], m.get("media_type", "IMAGE"),
                          datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00")),
                          likes=int(m.get("like_count", 0) or 0), comments=int(m.get("comments_count", 0) or 0),
                          media_url=m.get("thumbnail_url") or m.get("media_url"), caption=m.get("caption", "") or "")
            try:
                ins = self._get(f"{p.id}/insights", {"metric": "reach,saved,shares"})
                vals = {i["name"]: int((i.get("values") or [{}])[0].get("value", 0) or 0) for i in ins.get("data", [])}
                p.reach, p.saves, p.shares = vals.get("reach", 0), vals.get("saved", 0), vals.get("shares", 0)
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                pass                                            # some media types lack some metrics
            posts.append(p)
        return posts


def weekly_report(posts: list[PostStats], now: datetime) -> str:
    week = [p for p in posts if now - p.timestamp <= timedelta(days=7)]
    prev = [p for p in posts if timedelta(days=7) < now - p.timestamp <= timedelta(days=14)]
    if not posts:
        return "Instagram report: no posts to analyse yet."
    lines = ["Instagram, last 7 days"]
    if week:
        reach = sum(p.reach for p in week)
        lines.append(f"- {len(week)} post(s), total reach {reach}, interactions {sum(p.interactions for p in week)}")
        if prev and sum(p.reach for p in prev):
            change = (reach - sum(p.reach for p in prev)) / sum(p.reach for p in prev) * 100
            lines.append(f"- Reach {'up' if change >= 0 else 'down'} {abs(change):.0f}% on the week before")
        best = max(week, key=lambda p: (p.engagement, p.reach))
        lines.append(f"- Best post: \"{best.caption[:60]}\" ({best.engagement:.1%} engagement, reach {best.reach})")
    else:
        lines.append("- No posts this week. Consistency matters more than volume: about one a day is the plan.")
    by_type: dict[str, list[float]] = {}
    for p in posts:
        if p.reach:
            by_type.setdefault(p.media_type, []).append(p.reach)
    if len(by_type) > 1:
        ranked = sorted(by_type.items(), key=lambda kv: -mean(kv[1]))
        top, low = ranked[0], ranked[-1]
        if mean(low[1]):
            lines.append(f"- {_kind(top[0])} reach {mean(top[1]) / mean(low[1]):.1f}x more people than "
                         f"{_kind(low[0])} (last {len(posts)} posts)")
    timed = [p for p in posts if p.reach]
    if len(timed) >= 6:
        by_day: dict[int, list[float]] = {}
        for p in timed:
            by_day.setdefault(p.timestamp.astimezone(IST).weekday(), []).append(p.engagement)
        best_day = max(by_day.items(), key=lambda kv: mean(kv[1]))
        hours = sorted(p.timestamp.astimezone(IST).hour for p in sorted(timed, key=lambda p: -p.engagement)[:3])
        lines.append(f"- Best day so far: {DAYS[best_day[0]]}; top posts went out around "
                     + ", ".join(f"{h:02d}:00" for h in hours))
    return "\n".join(lines)


def best_hour(posts: list[PostStats], minimum: int = 6) -> int | None:
    """The local hour of the best-engaging posts, once there are enough posts with reach to judge."""
    timed = [p for p in posts if p.reach]
    if len(timed) < minimum:
        return None
    top = sorted(timed, key=lambda p: -p.engagement)[:3]
    hours = sorted(p.timestamp.astimezone(IST).hour for p in top)
    return hours[len(hours) // 2]                      # the median of the top three


def _kind(media_type: str) -> str:
    return {"CAROUSEL_ALBUM": "Carousels", "IMAGE": "Single photos", "VIDEO": "Reels", "REELS": "Reels"}.get(
        media_type, media_type.title())


# -- page look ---------------------------------------------------------------------------------
@dataclass
class Look:
    brightness: float                  # 0..1
    saturation: float                  # 0..1
    warmth: float                      # -1 (cool) .. 1 (warm)
    palette: list[tuple[int, int, int]] = field(default_factory=list)   # dominant colours, RGB


def look_of(image: np.ndarray) -> Look:
    small = cv2.resize(image, (64, 64), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.float32)
    b, g, r = (small.reshape(-1, 3).astype(np.float32) / 255.0).T
    warmth = float(np.clip(np.mean(r) - np.mean(b), -1, 1) * 2)
    pixels = small.reshape(-1, 3).astype(np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, labels, centers = cv2.kmeans(pixels, 3, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
    order = np.argsort(-np.bincount(labels.flatten(), minlength=3))
    palette = [tuple(int(c) for c in centers[i][::-1]) for i in order]
    return Look(float(np.mean(hsv[:, 2]) / 255.0), float(np.mean(hsv[:, 1]) / 255.0), max(-1.0, min(1.0, warmth)),
                palette)


@dataclass
class GridProfile:
    looks: list[Look]

    @property
    def target(self) -> Look | None:
        if not self.looks:
            return None
        return Look(mean(lk.brightness for lk in self.looks), mean(lk.saturation for lk in self.looks),
                    mean(lk.warmth for lk in self.looks))

    def cohesion(self) -> float:
        """0..1. High when the grid's brightness, saturation and warmth are consistent."""
        if len(self.looks) < 3:
            return 1.0
        spread = (pstdev(lk.brightness for lk in self.looks) + pstdev(lk.saturation for lk in self.looks)
                  + pstdev(lk.warmth for lk in self.looks) / 2) / 2.5
        return max(0.0, 1.0 - spread * 4)

    def fit(self, look: Look) -> float:
        t = self.target
        if t is None:
            return 1.0
        d = abs(look.brightness - t.brightness) + abs(look.saturation - t.saturation) + abs(look.warmth - t.warmth) / 2
        return max(0.0, 1.0 - d)

    def advice(self) -> str:
        t = self.target
        if t is None:
            return "Page look: not enough posts yet to judge how the grid sits together."
        c = self.cohesion()
        tone = ("bright" if t.brightness > 0.6 else "dark" if t.brightness < 0.4 else "mid-tone") + ", " + \
               ("warm" if t.warmth > 0.15 else "cool" if t.warmth < -0.15 else "neutral") + ", " + \
               ("colourful" if t.saturation > 0.45 else "muted" if t.saturation < 0.25 else "natural colour")
        verdict = ("The grid looks cohesive." if c >= 0.7 else
                   "The grid looks a little mixed." if c >= 0.45 else
                   "The grid looks scattered: posts don't sit well together.")
        last = self.looks[0] if self.looks else None
        hint = ""
        if last is not None and t is not None and abs(last.brightness - t.brightness) > 0.2:
            hint = " The latest post stands out from the rest; the next cover should lean back to the grid's tone."
        return f"Page look: {tone}. {verdict} (cohesion {c:.0%}).{hint}"


def profile_from_paths(paths: list[str]) -> GridProfile:
    looks = []
    for p in paths[:9]:
        img = read_image(p)
        if img is not None:
            looks.append(look_of(img))
    return GridProfile(looks)


def profile_from_bytes(blobs: list[bytes]) -> GridProfile:
    looks = []
    for b in blobs[:9]:
        img = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            looks.append(look_of(img))
    return GridProfile(looks)
