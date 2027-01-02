"""Studio drafts: a brief and some photos in, finished boards and a caption out, ready for the approval desk.

A draft is made in the background in two steps, words then boards, and a person can change anything at any point:
their words always win over a model's. Nothing here publishes. `submit` puts the finished draft on the same approval
desk as every other post, and the publisher takes it from there.

Faces: a photo goes on a board with faces blurred unless a consent record covers it. The gate checks that record again
when the draft is submitted and approved, and withdrawing consent pulls back anything not yet posted.
"""
from __future__ import annotations

import json
import math
import re
import secrets
import shutil
import threading
from collections import deque
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path

from PIL import Image, ImageOps

from app.media.cover import BrandKit, make_announcement, make_cover
from app.studio import own, thinking
from app.studio.library import Library, now_iso
from app.studio.people import FaceReader
from app.studio.picker import choose, cleared_by
from app.studio.pipeline import SIZES, Pipeline, PipelineError

KINDS = {"single": "one picture", "dump": "photo dump", "reel": "reel"}
CHANNELS = ("instagram", "linkedin", "x")
LIMITS = {"headline": 70, "second": 110, "detail": 70, "slug": 60, "caption": 2200}
MAX_BOARDS = 10                       # Instagram's own limit for one post
MAX_PHOTOS = 24
MAX_VERSIONS = 8                      # finished pictures kept per draft, the one showing included
DRAWN = ("ground", "layout", "format", "seed", "headline", "second", "detail", "slug", "photos", "slides")
MADE = ("boards", "video", "made_with", "designer", "faces", "blurred", "why", "measure", "problems")
FREE_TO_EDIT = {"brief", "files", "photos", "slides", "ground", "layout", "format", "channel", "post_at", "event",
                *LIMITS}
BY_PERSON = "you"
CLAUDE_STEP = "Claude is designing it (this takes a while)"
OPENER = re.compile(r"^\s*(?:please\s+)?(?:(?:can|could) you\s+)?(?:make|create|do|design|write|draft|prepare)\s+"
                    r"(?:me\s+)?(?:an?\s+)?(?:\w+\s+){0,2}?(?:post|dump|reel|carousel|cover)s?\s+"
                    r"(?:about|for|on|from|of)\s+", re.I)

WRITE = """Plan one {what} on {channel} for {org}, {about}, then write its words.
Use ONLY the brief and the facts given. Never invent numbers, names, schools, dates, quotes or results; a number may
appear only if it is in the brief or the facts. Never name or describe a child. The name is {org}: never add
a word to it.
Plain, specific and warm, like a student wrote it. No hype words, no emoji in the headline.
{rules}

{think}

Reply with JSON only:
{{"plan": {shape},
"headline": "the one thing to read, at most 7 words", "second": "one line that adds to it, at most 12 words, or
empty",
"detail": "date, place or number if the brief gives one, as BIG | small, or empty", "caption": "the caption"}}"""


class StudioError(ValueError):
    """Something a person can fix. The text is shown to them."""


def _reply(text):
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        return json.loads(m.group(0), strict=False) if m else None
    except ValueError:
        return None


def parse_plan(text) -> dict | None:
    got = _reply(text)
    return thinking.check(got.get("plan")) if isinstance(got, dict) else None


def parse_words(text) -> dict | None:
    got = _reply(text)
    if not isinstance(got, dict) or not str(got.get("headline") or "").strip() \
            or not str(got.get("caption") or "").strip():
        return None
    return {k: str(got.get(k) or "").strip().strip('"') for k in ("headline", "second", "detail", "caption")}


JOINING_WORDS = frozenset(("a", "an", "the", "of", "to", "in", "on", "at", "for", "and", "with", "from", "by", "or"))


def short_headline(topic: str) -> str:
    """The first thing a sentence says, never cut off on a joining word."""
    first = re.split(r"[,.;:!?]\s", topic, maxsplit=1)[0]
    words = (first if len(first.split()) >= 2 else topic).split()[:8]
    while len(words) > 2 and words[-1].lower().strip(",") in JOINING_WORDS:
        words.pop()
    return " ".join(words)


def arrange(photos: list[str]) -> list[dict]:
    """A photo dump's pages: the cover first, then the rest one, two or three to a page, never more than ten pages."""
    n = len(photos)
    if n < 2:
        return []
    cover = 3 if n >= 8 else 1
    rest = photos[cover:]
    pages = min(MAX_BOARDS - 1, max(1, math.ceil(len(rest) / 1.6)), len(rest))
    sizes = [len(rest) // pages + (1 if i < len(rest) % pages else 0) for i in range(pages)]
    order = sorted(range(pages), key=lambda i: (i % 2 == 0, i))        # alternate full pages with busy ones
    shuffled = [0] * pages
    for size, i in zip(sizes, order, strict=True):
        shuffled[i] = size
    out, at = [], 0
    for size in shuffled:
        out.append({"photos": rest[at:at + size], "words": ""})
        at += size
    return out


class Studio:
    def __init__(self, lib: Library, pipeline: Pipeline, *, name: str, about: str, hashtags: str = "",
                 ask: Callable[[str, str], tuple[str, str] | None] = lambda _s, _u: None,
                 consents: Callable[[], dict] = dict,
                 allowed: Callable[[str, set[int]], tuple[bool, dict]] | None = None,
                 rules: Callable[[str], str] = lambda _c: "", retired: list[str] | None = None,
                 kit: BrandKit | None = None, on_change: Callable[[], None] = lambda: None,
                 on_words_wanted: Callable[[dict, str, str], None] | None = None,
                 on_drawn: Callable[[dict], None] = lambda _d: None,
                 plain_caption: Callable[[str, str], str] | None = None,
                 faces: Callable[[], object] | None = None) -> None:
        self.lib, self.pipeline = lib, pipeline
        self.name, self.about, self.hashtags = name, about, hashtags
        self.ask, self.consents, self.allowed, self.rules = ask, consents, allowed, rules
        self.retired = [*(retired or []), *pipeline.retired_names()]
        self.kit, self.on_change, self.on_words_wanted = kit or BrandKit(), on_change, on_words_wanted
        self.on_drawn = on_drawn
        self.plain_caption = plain_caption or (lambda topic, _channel: f"{topic}.\n\n{self.hashtags}".strip())
        self.boards = lib.inner / "boards"
        self.own = own.OwnDesigns(self, faces or FaceReader)
        self.errors: list[str] = []
        self._queue: deque[tuple[str, str]] = deque()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        for d in self.drafts():                              # the server stopped half way through: start those again
            if d["status"] == "making":
                self.enqueue(d["id"], "words" if not d["caption"] else "boards")
            for layout in (d["options"] or {}).get("wait", []):
                self.enqueue(d["id"], f"try {d['options']['id']} {layout}")

    # -- storage ----------
    def draft(self, did: str) -> dict | None:
        r = self.lib.one("SELECT body FROM drafts WHERE id=?", (did,))
        return _read(r["body"]) if r else None

    def drafts(self, limit: int = 200) -> list[dict]:
        return [_read(r["body"]) for r in self.lib.rows(
            "SELECT body FROM drafts ORDER BY created DESC, rowid DESC LIMIT ?", (limit,))]

    def _save(self, d: dict) -> None:
        self.lib.run("INSERT INTO drafts VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                     (d["id"], d["at"], json.dumps(d)))

    def patch(self, did: str, **fields) -> dict | None:
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                return None
            d.update(fields)
            self._save(d)
        self.on_change()
        return d

    # -- the name, and numbers ----------
    def right_name(self, text: str) -> str:
        """Any retired form of the name becomes the name."""
        for old in self.retired:
            pattern = r"[\W_]*".join(re.escape(w) for w in old.split())
            text = re.sub(pattern, lambda _m: self.name, text, flags=re.I)
        return text

    def clean(self, key: str, value) -> str:
        text = self.right_name(str(value or "")).replace("\r\n", "\n")
        if key != "caption":
            text = re.sub(r"\s+", " ", text)
        return text.strip()[:LIMITS.get(key, 2000)]

    def _facts(self, d: dict) -> str:
        ev = self.lib.event(d["event"])
        lines = []
        if ev:
            lines.append(f"Event: {ev['name']}, {date.fromisoformat(ev['day']):%d %B %Y}")
        kinds = {self.lib.photo(p)["category"] for p in d["photos"] if self.lib.photo(p)} - {""}
        if kinds:                                             # what kind of pictures, never who is in them
            lines.append("The pictures show: " + ", ".join(sorted(kinds)))
        return "\n".join(lines)

    def backed(self, d: dict, *texts: str) -> tuple[bool, dict]:
        """Is every number in these words in the brief, the event or the confirmed facts?"""
        if self.allowed is None:
            return True, {}
        known = f"{d['brief']} {self._facts(d)} " + " ".join(d[k] for k in LIMITS if d["written"].get(k) == BY_PERSON)
        numbers = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", known) if n.replace(",", "").isdigit()}
        return self.allowed("\n".join(t for t in texts if t), numbers)

    # -- making and changing ----------
    def create(self, by: str, *, brief: str = "", kind: str = "single", channel: str = "instagram", event: str = "",
               photos: list[str] | None = None, count: int = 0, designer: str = "house", post_request: str = "",
               claims: dict | None = None, written_by: str = "", plan: dict | None = None,
               post_at: str = "", follows: str = "", **words) -> dict:
        """post_request, claims and written_by: words already written and checked by the social department, for a post
        someone asked for in chat. It is sent for approval by itself once it is drawn. follows: the draft this one
        is the follow-up to, and post_at the time planned for it."""
        brief = self.right_name(re.sub(r"\s+", " ", brief or "").strip())[:600]
        ev = self.lib.event(event)
        if event and ev is None:
            raise StudioError("That event isn't in the library any more.")
        if not brief and ev is None and not words.get("headline"):
            raise StudioError("Say what the post is about, or pick an event.")
        if kind not in KINDS or channel not in CHANNELS:
            raise StudioError("Pick what to make and where it goes.")
        brief = brief or (ev["name"] if ev else "")
        why = []
        if photos:
            chosen = self._check_photos(photos)
        else:
            want = max(0, min(MAX_PHOTOS, count)) or {"single": 3, "dump": 9, "reel": 6}[kind]
            got = choose(self.lib, brief=brief, event=event or None, count=want)
            chosen, why = [p["id"] for p in got["selected"]], got["left_out"][:20]
        if kind == "dump" and len(chosen) < 2:
            raise StudioError("A photo dump needs at least two photos that are ready. Add some, or pick another event.")
        if kind == "reel" and len(chosen) < 2:
            raise StudioError("A reel needs at least two photos that are ready.")
        last = next((x for x in self.drafts(20) if not x["own"]), None)
        fmt = "reel" if kind == "reel" else words.pop("format", "") or "post"
        ground = words.pop("ground", "") or ("dark" if last and last["ground"] == "red" else "red" if last else "dark")
        d = {"id": secrets.token_hex(5), "at": now_iso(), "by": by, "kind": kind, "channel": channel,
             "format": fmt if fmt in SIZES else "post", "brief": brief, "event": event, "photos": chosen,
             "left_out": why, "slides": arrange(chosen) if kind == "dump" else [], "ground": ground,
             "layout": words.pop("layout", ""), "made_with": "", "designer": designer,
             "seed": secrets.randbelow(10 ** 6),
             "headline": "", "second": "", "detail": "", "slug": self.name + (f" · {ev['name']}" if ev and ev["name"]
                                                                               != "Photos" else ""),
             "caption": "", "written": {}, "written_by": "", "status": "making", "step": "writing the words",
             "problem": "", "boards": [], "video": "", "checks": [], "faces": [], "blurred": 0, "media": [],
             "request": "", "versions": [], "options": None, "why": {}, "measure": {}, "problems": [], "reviews": [],
             "post_request": post_request, "claims": claims or {}, "plan": None, "picked": bool(photos),
             "follows": follows, "post_at": post_at, "own": False, "files": [], "not_faces": "",
             "rev": 1}
        for k in LIMITS:
            if str(words.get(k) or "").strip():
                d[k], d["written"][k] = self.clean(k, words[k]), written_by or BY_PERSON
        d["written_by"] = written_by
        d["slug"] = self.clean("slug", d["slug"])
        plan = self._plan_backed(d, plan)
        if plan is not None:
            self._use(d, plan)
        self._save(d)
        self.enqueue(d["id"], "words")
        return d

    def _check_photos(self, ids: list[str]) -> list[str]:
        ids = list(dict.fromkeys(str(i) for i in ids))
        if len(ids) > MAX_PHOTOS:
            raise StudioError(f"That's {len(ids)} photos. A post can use {MAX_PHOTOS} at most.")
        for i in ids:
            p = self.lib.photo(i)
            if p is None or p["status"] not in ("kept", "check"):
                raise StudioError("One of those photos isn't in the library any more.")
            if p["kind"] != "image":
                raise StudioError("Video clips are stored and labelled, but posts are made from photos for now.")
        return ids

    def edit(self, did: str, changes: dict, by: str = "") -> dict:
        """A person's changes. Pictures are drawn again only when something on them changed. `by` may use the files
        they uploaded for a design of their own."""
        bad = set(changes) - FREE_TO_EDIT
        if bad:
            raise StudioError(f"These can't be changed: {', '.join(sorted(bad))}")
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            if (set(changes) - own.MAY_CHANGE) if d["own"] else "files" in changes:
                raise StudioError("That can't be changed on a finished design. Add a new version of it instead."
                                  if d["own"] else "Only a design of your own can take new files.")
            before, before_but_layout, words = look(d), look(d, but="layout"), [d[k] for k in LIMITS]
            for k in LIMITS:
                if k in changes:
                    new = self.clean(k, changes[k])
                    if new != d[k]:
                        d[k] = new
                        d["written"][k] = BY_PERSON
            if "photos" in changes:
                d["photos"], d["picked"] = self._check_photos(changes["photos"]), True
                if d["kind"] != "single" and len(d["photos"]) < 2:
                    raise StudioError(f"A {KINDS[d['kind']]} needs at least two photos.")
                d["slides"] = arrange(d["photos"]) if d["kind"] == "dump" else []
            if "slides" in changes and d["kind"] == "dump":
                words = [self.clean("headline", (s or {}).get("words", "")) for s in changes["slides"]]
                for s, w in zip(d["slides"], words, strict=False):
                    s["words"] = w
            if "ground" in changes:
                d["ground"] = "red" if changes["ground"] == "red" else "dark"
            if "layout" in changes:
                d["layout"] = changes["layout"] if changes["layout"] in self.pipeline.layouts() else ""
            if "format" in changes and d["kind"] != "reel":
                d["format"] = changes["format"] if changes["format"] in ("post", "square") else "post"
            if "channel" in changes:
                if changes["channel"] not in CHANNELS:
                    raise StudioError("Pick Instagram, LinkedIn or X.")
                d["channel"] = changes["channel"]
            if "post_at" in changes:
                d["post_at"] = _when(changes["post_at"])
            if not d["headline"] and d["status"] != "making":
                raise StudioError("The picture needs a headline.")
            if "files" in changes:
                self.own.use(d, changes["files"], by)
            redraw = look(d) != before
            if look(d, but="layout") != before_but_layout:
                self._drop_options(d)                         # they show the old words or photos
            if words != [d[k] for k in LIMITS]:
                d["claims"] = {}                              # the facts that were checked were for the old words
            d["rev"] += 1
            if redraw:
                d.update(status="making", step="drawing", designer="house", problem="")
            else:
                d["checks"] = self._word_checks(d) + [c for c in d["checks"] if c.get("about") != "words"]
            self._save(d)
        if redraw:
            self.enqueue(did, "boards")
        self.on_change()
        return d

    def another(self, did: str) -> dict:
        """Same words and photos, a different design."""
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            _not_own(d)
            d.update(seed=d["seed"] + 7, layout="", status="making", step="drawing", designer="house", problem="",
                     tried=[*d.get("tried", []), d["made_with"]][-4:], rev=d["rev"] + 1)
            self._drop_options(d)
            self._save(d)
        self.enqueue(did, "boards")
        return d

    def redesign(self, did: str) -> dict:
        """Ask the AI designer for a one-off board."""
        problem = self.pipeline.designer_problem()
        if problem:
            raise StudioError(f"The AI designer can't run: {problem}.")
        d = self.draft(did)
        if d is None:
            raise StudioError("That draft is gone.")
        _not_own(d)
        if d["kind"] != "single":
            raise StudioError("The AI designer makes single pictures. Photo dumps and reels use the house layouts.")
        d = self.patch(did, designer="claude", status="making", step=CLAUDE_STEP,
                       problem="", rev=d["rev"] + 1)
        self.enqueue(did, "boards")
        return d

    # -- every design, and every version ----------
    def try_designs(self, did: str) -> dict:
        """Draw this post's first picture in every ready-made design, to choose by eye. Free, a few seconds each."""
        if not self.pipeline.installed:
            raise StudioError("This needs the design pipeline, which isn't installed on this computer.")
        layouts = self.pipeline.layouts()
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            _not_own(d)
            if d["status"] != "ready":
                raise StudioError("Wait until it is drawn, then try the other designs.")
            self._drop_options(d)
            d["options"] = {"id": secrets.token_hex(4), "total": len(layouts), "wait": layouts, "items": []}
            self._save(d)
        for layout in layouts:
            self.enqueue(did, f"try {d['options']['id']} {layout}")
        self.on_change()
        return d

    def _try(self, did: str, token: str, layout: str) -> None:
        d = self.draft(did)
        if d is None or (d["options"] or {}).get("id") != token:
            return                                            # the words or photos changed since: these are no use now
        made = None
        out = self.boards / did / f"o-{token}" / layout
        try:
            photos, ids, _, _ = self._pictures(d)
            if d["kind"] == "dump":                           # only the cover is tried, with the photos the cover has
                inside = {p for s in d["slides"] for p in s["photos"]}
                front = [i for i, p in enumerate(ids) if p not in inside] or list(range(len(ids)))
                photos, ids = [photos[i] for i in front], [ids[i] for i in front]
            spec = self._spec(dict(d, layout=layout, slides=[]), photos, ids)
            got = self.pipeline.house(dict(spec, name=f"{did}-{token}-{layout}"), out)
            if got["layout"] == layout:                       # with too few photos the pack draws another design
                jpg = self.boards / did / f"o-{token}" / f"{layout}.jpg"
                with Image.open(got["files"][0]) as img:
                    img.convert("RGB").save(jpg, "JPEG", quality=88)
                made = {"layout": layout, "board": jpg.relative_to(self.boards).as_posix(), "measure": got["measure"],
                        "problems": [str(r["says"])[:200] for r in got["rules"] if r["hard"]]}
        except (PipelineError, StudioError, OSError, ValueError, LookupError) as exc:
            self.errors = [*self.errors, f"{now_iso()} {layout}: {exc}"][-20:]
        finally:
            shutil.rmtree(out, ignore_errors=True)
        with self.lib.lock:
            d = self.draft(did)
            if d is None or (d["options"] or {}).get("id") != token:
                shutil.rmtree(self.boards / did / f"o-{token}", ignore_errors=True)
                return
            o = d["options"]
            o["wait"] = [x for x in o["wait"] if x != layout]
            o["items"] += [made] if made else []
            self._save(d)
        self.on_change()

    def _drop_options(self, d: dict) -> None:
        if d.get("options"):
            shutil.rmtree(self.boards / d["id"] / f"o-{d['options']['id']}", ignore_errors=True)
            d["options"] = None

    def restore(self, did: str, rev: int) -> dict:
        """Go back to an earlier version: its words, photos and picture, exactly as they were."""
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            if d["status"] == "making":
                raise StudioError("Wait until it is drawn, then go back.")
            old = next((v for v in d["versions"] if v["rev"] == rev), None)
            if old is None or not all((self.boards / b).is_file() for b in old["boards"]):
                raise StudioError("That version isn't kept any more.")
            for k in ("headline", "second", "detail", "slug"):
                if d[k] != old[k]:
                    d["written"][k], d["claims"] = BY_PERSON, {}
            before = look(d, but="layout")
            d.update({k: old[k] for k in (*DRAWN, *MADE)}, status="ready", step="", problem="", rev=d["rev"] + 1)
            if look(d, but="layout") != before:
                self._drop_options(d)                         # they show the other words or photos
            d["versions"] = [v for v in d["versions"] if v is not old] + [old]
            d["checks"] = self._word_checks(d) + old["checks"]
            self._save(d)
        self.on_change()
        return d

    def drop_old(self, bad: Callable[[dict], bool]) -> None:
        """Earlier versions that show something which may not be shown any more go, whatever became of the draft. The
        finished picture a draft shows now is not touched here: whoever calls this redraws or reports that one."""
        for d in self.drafts(100000):
            if not any(bad(v) for v in d["versions"]):
                continue
            with self.lib.lock:
                d = self.draft(d["id"])
                if d is None:
                    continue
                now = d["versions"][-1:] if d["status"] == "ready" else []
                gone = [v for v in d["versions"] if bad(v) and v not in now]
                if any(v["boards"] == d["boards"] for v in gone):          # being replaced, and still on the screen
                    d.update(boards=[], video="")
                self._delete_versions(d, gone)
                self._save(d)
        self.on_change()

    def _delete_versions(self, d: dict, gone: list[dict]) -> None:
        kept = [v for v in d["versions"] if v not in gone]
        safe = {(self.boards / b).parent for v in kept for b in v["boards"]} | {
            (self.boards / b).parent for b in d["boards"]}
        for folder in {(self.boards / b).parent for v in gone for b in v["boards"]} - safe:
            shutil.rmtree(folder, ignore_errors=True)
        d["versions"] = kept

    def delete(self, did: str) -> None:
        self.lib.run("DELETE FROM drafts WHERE id=?", (did,))
        shutil.rmtree(self.boards / did, ignore_errors=True)
        self.own.delete(did)
        self.on_change()

    # -- the background line ----------
    def enqueue(self, did: str, what: str) -> None:
        if (did, what) not in self._queue:
            self._queue.append((did, what))
        self._wake.set()

    def drain(self) -> int:
        n = 0
        while self._queue and not self._stop.is_set():
            did, what = next((j for j in self._queue if not j[1].startswith("try ")), self._queue[0])
            self._queue.remove((did, what))                   # a post somebody waits for goes before tried designs
            self._do(did, what)
            n += 1
        return n

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                self.drain()
                self._wake.wait(5)
                self._wake.clear()
        self._thread = threading.Thread(target=loop, name="studio", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)                     # a drawing under way is started again next time
            self._thread = None

    def _do(self, did: str, what: str) -> None:
        d = self.draft(did)
        if d is None:
            return
        if what.startswith("try "):
            self._try(did, *what.split()[1:])
            return
        try:
            if d["own"]:
                self.own.build(d)
                return
            if what == "words":
                self._words(d)
                what = "boards"
                d = self.draft(did)
                if d is None:
                    return
            if what == "boards":
                self._boards(d)
        except (PipelineError, StudioError, OSError, ValueError, RuntimeError) as exc:
            self.errors = [*self.errors, f"{now_iso()} {exc}"][-20:]
            self.patch(did, status="failed", step="", problem=str(exc)[:300])
        now = self.draft(did)
        if now is not None and now["post_request"] and now["status"] in ("ready", "failed"):
            self.on_drawn(now)                                # asked for in chat: it goes to approval by itself

    # -- words ----------
    def prompt(self, d: dict) -> tuple[str, str]:
        system = WRITE.format(what=KINDS[d["kind"]], channel=d["channel"], org=self.name, about=self.about,
                              rules=self.rules(d["channel"]), think=thinking.THINK, shape=thinking.SHAPE)
        return system, (f"BRIEF: {d['brief']}\n\nFACTS:\n{self._facts(d) or '(none)'}\n"
                        f"The year now is {date.today().year}.")

    def _plan_backed(self, d: dict, plan: dict | None) -> dict | None:
        """The old and the new thing are on the picture, so a number there is held to the same rule as the words. So
        is a follow-up's message: it is the brief of the next post, and a brief is believed."""
        if plan is None:
            return None
        years = {str(date.today().year + i) for i in (-1, 0, 1)}
        drawn = [x for x in (plan["before"], plan["after"]) if x not in years]
        if not self.backed(d, *drawn)[0]:
            return None
        f = plan.get("follow_up")
        return dict(plan, follow_up=None) if f and not self.backed(d, f["message"], f["why"])[0] else plan

    @staticmethod
    def _use(d: dict, plan: dict) -> bool:
        """Take a plan. True if the picture changes because of it."""
        drawn = ("framework", "before", "after")
        changed = d["plan"] is None or any(d["plan"][k] != plan[k] for k in drawn)
        d["plan"] = plan
        words_only = all(x in thinking.WORDS_ONLY for x in thinking.FRAMEWORKS[plan["framework"]][1])
        if d["kind"] == "single" and words_only and not d["picked"]:
            d["photos"] = []              # chosen by the studio, and this idea has no place for them
        return changed

    def _words(self, d: dict) -> None:
        need = [k for k in ("headline", "caption") if not d[k]]
        if not need and (d["plan"] or d["post_request"]):
            if d["plan"] and d["post_request"] and d["written_by"] != "Claude" and not d["plan"]["by_rules"]:
                self._criticise(d)                         # written at once by a free model, for a post asked in chat
            self._think(d["id"], None)
            return
        self.patch(d["id"], step="thinking of ideas")
        system, user = self.prompt(d)
        got = self.ask(system, user)
        if got and parse_words(got[0]) and parse_plan(got[0]) is None:          # it wrote without thinking: once more
            again = self.ask(system, f"{user}\n\nYour last reply had no finished plan. Think first: every part of it.")
            got = again if again and parse_words(again[0]) else got
        plan, words = (parse_plan(got[0]), parse_words(got[0])) if got else (None, None)
        by = got[1] if got else ""
        if need and not self._usable(d, words):
            words, by = self.plain_words(d), "a plain template (no writing model was free)"
        elif need and plan is not None:
            plan, words = self._attack(d, system, user, plan, words)
        self._think(d["id"], plan)
        if not need:                  # a person wrote every word: only the design needed an idea
            return
        self.take_words(d["id"], words, by)
        if self.on_words_wanted is not None:
            self.on_words_wanted(self.draft(d["id"]), system + thinking.ALONE, user)

    def _usable(self, d: dict, words: dict | None) -> bool:
        return words is not None and self.backed(d, *words.values())[0] \
            and not (d["channel"] == "x" and len(words["caption"]) > 270)

    def _attack(self, d: dict, system: str, user: str, plan: dict, words: dict) -> tuple[dict, dict]:
        """Two or three rounds of critique and fixing, before anything is drawn."""
        kept = {k: d[k] for k in LIMITS if d["written"].get(k) == BY_PERSON}

        def judge(text: str) -> dict | None:
            self.patch(d["id"], step="looking for what is wrong with the idea")
            got = self.ask(thinking.CRITIC.format(questions=thinking.QUESTIONS), text)
            return thinking.read_round(_reply(got[0])) if got else None

        def rewrite(rounds: list[dict], plan: dict, words: dict) -> tuple[dict, dict] | None:
            self.patch(d["id"], step="fixing the idea")
            said = rounds[-1]
            tell = (f"{user}\n\nYOUR LAST IDEA: {plan['chosen']}\n"
                    f"YOUR LAST WORDS: {json.dumps(words, ensure_ascii=False)}\n"
                    f"A CRITIC WHO SAW ONLY THE POST thinks it is about: {said['reads_as']}\nAND SAYS:\n- "
                    + "\n- ".join(said["problems"])
                    + ("\nThe idea is not worth saving. Choose a different one." if said["verdict"] == "drop" else
                       "\nFix every point. If the idea itself is the trouble, drop it and choose a different one.")
                    + (f"\nThese are a person's words and stay: {json.dumps(kept, ensure_ascii=False)}"
                       if kept else ""))
            got = self.ask(system, tell)
            new = (parse_plan(got[0]), parse_words(got[0])) if got else (None, None)
            if new[0] is None or self._plan_backed(d, new[0]) is None or not self._usable(d, new[1]):
                return None
            return new[0], {**new[1], **kept}
        return thinking.attack(judge, rewrite, plan, {**words, **kept}, d["brief"])

    def _criticise(self, d: dict) -> None:
        system, user = self.prompt(d)
        before = {k: d[k] for k in ("headline", "second", "detail", "caption")}
        plan, words = self._attack(d, system, user, d["plan"], before)
        self._think(d["id"], plan)
        if words != before and self.take_words(d["id"], words, d["written_by"]) is not None:
            self.patch(d["id"], claims={})                    # new words: checked again by the studio when it is sent

    def _think(self, did: str, plan: dict | None) -> bool:
        """Keep the plan, or one made by rules when there is none. True if the picture changes because of it."""
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                return False
            plan = self._plan_backed(d, plan)
            if plan is None and d["plan"] is not None:
                return False
            changed = self._use(d, plan or thinking.guess(d["brief"], len(d["photos"])))
            self._save(d)
        return changed

    def plain_words(self, d: dict) -> dict:
        topic = OPENER.sub("", d["brief"]).strip().rstrip(".") or d["brief"]
        topic = topic[:1].upper() + topic[1:]
        ev = self.lib.event(d["event"])
        day = f"{date.fromisoformat(ev['day']):%d %B %Y}" if ev else ""
        return {"headline": short_headline(topic), "second": "", "detail": day,
                "caption": self.plain_caption(topic, d["channel"])}

    def take_words(self, did: str, words: dict, by: str) -> bool:
        """Fill in words, leaving everything a person wrote. True if anything on the picture changed."""
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                return False
            changed = False
            for k in ("headline", "second", "detail", "caption"):
                if d["written"].get(k) != BY_PERSON and words.get(k, "") != d[k]:
                    d[k] = self.clean(k, words.get(k, ""))
                    changed |= k != "caption"
            d["written_by"] = by
            if changed:
                self._drop_options(d)
            self._save(d)
        return changed

    def better_words(self, did: str, text: str, by: str) -> bool:
        """Claude's version arrived. It replaces the quick one unless the draft has been sent or can't be trusted."""
        d, words = self.draft(did), parse_words(text)
        if d is None or words is None or d["request"] or not self.backed(d, *words.values())[0]:
            return False
        if d["channel"] == "x" and len(words["caption"]) > 270:
            return False
        plan = parse_plan(text)
        rethought = plan is not None and self._think(did, plan)
        if self.take_words(did, words, by) or rethought:
            self.patch(did, status="making", step="drawing")
            self.enqueue(did, "boards")
        else:
            self.on_change()
        return True

    # -- boards ----------
    def picture_of(self, p: dict, consents: dict) -> tuple[Path, str | None, bool]:
        """(file, the consent it relies on, are faces blurred) for a photo going on a board."""
        if p["faces"] is None:
            raise StudioError(f"{p['name']} hasn't been checked for faces yet.")
        work, safe = (self.lib.inner / d / f"{p['id']}.jpg" for d in ("work", "safe"))
        if not p["faces"]:              # drawn as it is; the board can't be posted until its face check (ADR-0026)
            return work, None, False
        key = cleared_by(p, self.lib.event(p["event"]), consents)
        if key:
            return work, key, False
        if not safe.is_file():
            raise StudioError(f"{p['name']} has no face-safe copy.")
        return safe, None, True

    def _pictures(self, d: dict) -> tuple[list[dict], list[str], set[str], int]:
        """(the photos as the pipeline wants them, their ids, the consents they rely on, how many are blurred)"""
        consents = self.consents()
        photos, faces, blurred, keep = [], set(), 0, []
        for pid in d["photos"]:
            p = self.lib.photo(pid)
            if p is None or p["status"] not in ("kept", "check"):
                continue
            f, key, hidden = self.picture_of(p, consents)
            blurred += hidden
            if key:
                faces.add(key)
            with Image.open(f) as img:
                w, h = img.size
            photos.append({"src": f, "w": w, "h": h, "pos": _focus(p), "what": p["category"]})
            keep.append(pid)
        return photos, keep, faces, blurred

    def _boards(self, d: dict) -> None:
        self.patch(d["id"], step=CLAUDE_STEP if d["designer"] == "claude" else "drawing")
        photos, keep, faces, blurred = self._pictures(d)
        got: dict = {}
        out = self.boards / d["id"] / f"r{d['rev']}"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        checks: list[dict] = []
        if d["designer"] == "claude":
            got = self.pipeline.design(run_id=f"{d['id']}-{d['rev']}", brief=self._design_brief(d), fmt=d["format"],
                                       photos=photos[:4], outdir=out)
            files, layout = got["files"], "designed by Claude"
            checks.append({"level": "ok" if got["approved"] else "look", "about": "design",
                           "says": f"Claude's critic gave it {got['score'] or '?'}/10. {got['says']}".strip()})
        elif self.pipeline.installed:
            got = self.pipeline.house(self._spec(d, photos, keep), out)
            files, layout = got["files"], got["layout"]
            checks += [{"level": "fix" if r["hard"] else "look", "about": "design", "says": str(r["says"])[:300],
                        "rule": r["rule"]} for r in got["rules"]
                       if not str(r["says"]).startswith("CANNOT JUDGE")]     # the pack talking to its own developer
            if d["layout"] and layout != d["layout"]:
                checks.append({"level": "look", "about": "design", "says": f"The {d['layout']} design needs more "
                               f"photos than this post has, so {layout} was used."})
        else:
            files, layout = self._plain(d, photos, out), "plain"
            checks.append({"level": "look", "about": "design", "says": "Drawn as a plain cover: the design pipeline "
                           "isn't installed on this computer."})
        if d["plan"]:
            said = [thinking.said(d["plan"]), thinking.critique_said(d["plan"]),
                    None if d["follows"] else thinking.follow_up_said(d["plan"])]
            checks[:0] = [c for c in said if c]
            if d["plan"]["framework"] == "symbol" and d["designer"] != "claude" and not d["layout"]:
                checks.append({"level": "look", "about": "design", "says": "This idea wants a picture of its own, and a"
                               " ready-made design can only stand in for it. Ask for the AI designer to draw it."})
        boards = []
        for i, f in enumerate(files, 1):
            jpg = out / f"{i}.jpg"
            if f != jpg:
                with Image.open(f) as img:
                    img.convert("RGB").save(jpg, "JPEG", quality=95, subsampling=0)
                f.unlink()
            boards.append(jpg.relative_to(self.boards).as_posix())
        video = ""
        if d["kind"] == "reel":
            from app.media.reel import make_reel
            clip = out / "reel.mp4"
            make_reel([str(self.boards / boards[0]), *(str(p["src"]) for p in photos[:7])], str(clip))
            video = clip.relative_to(self.boards).as_posix()
        unseen = sum(1 for pid in keep if (self.lib.photo(pid) or {}).get("faces") == 0)
        if unseen:                      # "no face found" isn't "no face": the approver looks first (ADR-0026)
            checks.append({"level": "look", "about": "faces", "says": f"No face was found in {unseen} photo"
                           f"{'s' if unseen != 1 else ''}, but a face-finder can miss side-on, small or covered "
                           "faces. Whoever approves it confirms on the card that no face shows."})
        if blurred:
            checks.append({"level": "ok", "about": "faces", "says": f"Faces are blurred in {blurred} photo"
                           f"{'s' if blurred != 1 else ''}: no signed permission is recorded for "
                           f"{'them' if blurred != 1 else 'it'}."})
        with self.lib.lock:
            now = self.draft(d["id"])
            if now is None or now["rev"] != d["rev"]:              # changed while drawing: the newer one is queued
                shutil.rmtree(out, ignore_errors=True)
                return
            now.update(status="ready", step="", problem="", boards=boards, video=video, made_with=layout, photos=keep,
                       faces=sorted(faces), blurred=blurred, why=got.get("why") or {}, measure=got.get("measure") or {},
                       problems=[c["says"] for c in checks if c["level"] == "fix"])
            now["checks"] = self._word_checks(now) + checks
            now["versions"] = [*now["versions"], {
                "rev": now["rev"], "at": now_iso(), "checks": checks, **{k: now[k] for k in (*DRAWN, *MADE)}}]
            self._delete_versions(now, now["versions"][:-MAX_VERSIONS])
            tried = f"o-{(now['options'] or {}).get('id')}"
            used = {out, self.boards / d["id"] / tried} | {
                (self.boards / b).parent for v in now["versions"] for b in v["boards"]}
            for old in (self.boards / d["id"]).iterdir():     # half-drawn, or from before a permission changed
                if old not in used and not now["request"]:
                    shutil.rmtree(old, ignore_errors=True)
            self._save(now)
        self.on_change()

    def _spec(self, d: dict, photos: list[dict], ids: list[str]) -> dict:
        at = {pid: i for i, pid in enumerate(ids)}
        known = self.pipeline.layouts()
        recent = [x["made_with"] for x in self.drafts(6) if x["id"] != d["id"] and x["made_with"] in known][:2]
        slides = [{"photos": [at[p] for p in s["photos"] if p in at], "words": s["words"], "second": ""}
                  for s in d["slides"]]
        avoid, layout, turn = [*recent, *d.get("tried", [])], d["layout"], {}
        if not layout and d["plan"]:                          # the idea picks the design, never chance
            inside = {p for s in d["slides"] for p in s["photos"]}
            front = len([p for p in ids if p not in inside]) if d["kind"] == "dump" else len(ids)
            layout = thinking.design(d["plan"], front, [*known, *self.pipeline.planned()], avoid)
            if layout == "turn":
                turn = {k: d["plan"][k] for k in ("before", "after")}
        return {"name": f"{d['id']}-{d['rev']}", "format": d["format"], "ground": d["ground"], "seed": d["seed"],
                "avoid": avoid, "layout": layout, **turn,
                **{k: d[k] for k in ("headline", "second", "detail", "slug")},
                "photos": [{"src": str(p["src"].resolve()), "w": p["w"], "h": p["h"], "pos": p["pos"], "note": ""}
                           for p in photos], "slides": [s for s in slides if s["photos"]]}

    def _design_brief(self, d: dict) -> str:
        lines = [d["brief"], "", *(thinking.brief_lines(d["plan"]) if d["plan"] else []), "",
                 "Words to set, exactly:", f"Headline: {d['headline']}"]
        lines += [f"{k.capitalize()}: {d[k]}" for k in ("second", "detail") if d[k]]
        return "\n".join([*lines, f"Ground: {d['ground']}.", self._facts(d)])

    def _plain(self, d: dict, photos: list[dict], out: Path) -> list[Path]:
        files = [out / "p1.jpg"]
        if photos:
            make_cover(str(photos[0]["src"]), d["headline"], d["second"] or self.name, str(files[0]), self.kit)
        else:
            make_announcement(d["headline"], d["second"] or self.name, str(files[0]), self.kit)
        for i, p in enumerate(photos[1:MAX_BOARDS] if d["kind"] == "dump" else [], 2):
            files.append(out / f"p{i}.jpg")
            with Image.open(p["src"]) as img:
                ImageOps.fit(img.convert("RGB"), SIZES[d["format"]]).save(files[-1], "JPEG", quality=95)
        return files

    def _word_checks(self, d: dict) -> list[dict]:
        out = []
        ok, _ = self.backed(dict(d, written={}), *(d[k] for k in ("headline", "second", "detail", "caption")))
        if not ok:
            out.append({"level": "look", "about": "words",
                        "says": "There is a number here that isn't in the brief or the confirmed facts. Is it right?"})
        if d["channel"] == "x" and len(d["caption"]) > 280:
            out.append({"level": "fix", "about": "words",
                        "says": f"X allows 280 characters; this is {len(d['caption'])}."})
        if not d["caption"]:
            out.append({"level": "look", "about": "words", "says": "There is no caption yet."})
        return out

    # -- when permission or a photo goes away ----------
    def using(self, *, photo: str = "", event: str = "", key: str = "") -> list[dict]:
        def hit(d: dict) -> bool:
            if photo:
                return photo in d["photos"]
            if key and key in d["faces"]:
                return True
            return bool(event) and any((self.lib.photo(p) or {}).get("event") == event for p in d["photos"])
        return [d for d in self.drafts() if hit(d)]

    def drop_photo(self, d: dict, pid: str) -> None:
        """A photo was erased: every board showing it goes too, and the draft is made again without it."""
        shutil.rmtree(self.boards / d["id"], ignore_errors=True)
        photos = [p for p in d["photos"] if p != pid]
        self.patch(d["id"], photos=photos, slides=arrange(photos) if d["kind"] == "dump" else [], boards=[], video="",
                   versions=[], options=None, media=[], request="", rev=d["rev"] + 1, designer="house",
                   status="making", step="drawing")
        self.enqueue(d["id"], "boards")

    def redraw(self, did: str) -> None:
        """What may be shown has changed: draw it again, and keep nothing drawn under the old rules."""
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                return
            self._drop_options(d)
            self._delete_versions(d, d["versions"])
            d.update(status="making", step="drawing", rev=d["rev"] + 1, request="", media=[])
            self._save(d)
        self.enqueue(did, "boards")
        self.on_change()

    def status(self) -> dict:
        return {"installed": self.pipeline.installed, "version": self.pipeline.version(),
                "designer": self.pipeline.designer_problem() or "ready", "queued": len(self._queue),
                "layouts": self.pipeline.layouts(), "errors": self.errors[-3:]}


def _read(body: str) -> dict:
    """A draft from the library. Those made before versions and reviews existed get the empty fields."""
    d = json.loads(body)
    if d.get("plan"):
        d["plan"] = {"messages": [], "follow_up": None, "rounds": [], **d["plan"]}
    return {"plan": None, "picked": True, "follows": "",
            "versions": [], "options": None, "why": {}, "measure": {}, "problems": [], "reviews": [],
            "post_request": "", "claims": {}, "own": False, "files": [], "not_faces": "", **d}


def look(d: dict, but: str = "") -> str:
    """Everything that shows on the picture. Two drafts with the same look need no new drawing."""
    if d["own"]:
        return json.dumps([[f["id"] for f in d["files"]], d["channel"], d["not_faces"]])
    return json.dumps([d[k] for k in DRAWN if k not in ("seed", but)])


def _not_own(d: dict) -> None:
    if d["own"]:
        raise StudioError("This is a person's own design, so Arthur doesn't redraw it.")


def _focus(p: dict) -> str:
    """Where to hold the photo when it is cropped: on the people, else a little above the middle."""
    if not p["boxes"] or not p["width"] or not p["height"]:
        return "50% 45%"
    x = sum(b[0] + b[2] / 2 for b in p["boxes"]) / len(p["boxes"]) / p["width"]
    y = sum(b[1] + b[3] / 2 for b in p["boxes"]) / len(p["boxes"]) / p["height"]
    return f"{min(100, max(0, x * 100)):.0f}% {min(100, max(0, y * 100)):.0f}%"


def _when(value) -> str:
    """An ISO time with its zone, in the future, or empty for 'as soon as it is approved'."""
    if not value:
        return ""
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise StudioError("That isn't a time I can read.") from exc
    if at.tzinfo is None:
        raise StudioError("The time needs its time zone.")
    if at <= datetime.now(timezone.utc):
        raise StudioError("That time has already passed.")
    return at.astimezone(timezone.utc).isoformat()
