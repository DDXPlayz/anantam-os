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
from app.studio.library import Library, now_iso
from app.studio.picker import choose, cleared_by
from app.studio.pipeline import LAYOUTS, SIZES, Pipeline, PipelineError

KINDS = {"single": "one picture", "dump": "photo dump", "reel": "reel"}
CHANNELS = ("instagram", "linkedin", "x")
LIMITS = {"headline": 70, "second": 110, "detail": 70, "slug": 60, "caption": 2200}
MAX_BOARDS = 10                       # Instagram's own limit for one post
MAX_PHOTOS = 24
FREE_TO_EDIT = {"brief", "photos", "slides", "ground", "layout", "format", "channel", "post_at", "event", *LIMITS}
BY_PERSON = "you"
CLAUDE_STEP = "Claude is designing it (this takes a while)"
OPENER = re.compile(r"^\s*(?:please\s+)?(?:(?:can|could) you\s+)?(?:make|create|do|design|write|draft|prepare)\s+"
                    r"(?:me\s+)?(?:an?\s+)?(?:\w+\s+){0,2}?(?:post|dump|reel|carousel|cover)s?\s+"
                    r"(?:about|for|on|from|of)\s+", re.I)

WRITE = """Write the words for one {what} on {channel} for {org}, {about}.
Use ONLY the brief and the facts given. Never invent numbers, names, schools, dates, quotes or results; a number may
appear only if it is in the brief or the facts. Never name or describe a child. The name is {org}: never add
a word to it.
Plain, specific and warm, like a student wrote it. No hype words, no emoji in the headline.
{rules}

Reply with JSON only:
{{"headline": "the one thing to read, at most 7 words", "second": "one line that adds to it, at most 12 words, or
empty",
"detail": "date, place or number if the brief gives one, as BIG | small, or empty", "caption": "the caption"}}"""


class StudioError(ValueError):
    """Something a person can fix. The text is shown to them."""


def parse_words(text) -> dict | None:
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        got = json.loads(m.group(0), strict=False) if m else None
    except ValueError:
        return None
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
                 on_words_wanted: Callable[[dict, str, str], None] | None = None) -> None:
        self.lib, self.pipeline = lib, pipeline
        self.name, self.about, self.hashtags = name, about, hashtags
        self.ask, self.consents, self.allowed, self.rules = ask, consents, allowed, rules
        self.retired = [*(retired or []), *pipeline.retired_names()]
        self.kit, self.on_change, self.on_words_wanted = kit or BrandKit(), on_change, on_words_wanted
        self.boards = lib.inner / "boards"
        self.errors: list[str] = []
        self._queue: deque[tuple[str, str]] = deque()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        for d in self.drafts():                              # the server stopped half way through: start those again
            if d["status"] == "making":
                self.enqueue(d["id"], "words" if not d["caption"] else "boards")

    # -- storage ----------
    def draft(self, did: str) -> dict | None:
        r = self.lib.one("SELECT body FROM drafts WHERE id=?", (did,))
        return json.loads(r["body"]) if r else None

    def drafts(self, limit: int = 200) -> list[dict]:
        return [json.loads(r["body"]) for r in self.lib.rows(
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
               photos: list[str] | None = None, count: int = 0, designer: str = "house", **words) -> dict:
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
        last = next(iter(self.drafts(1)), None)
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
             "request": "",
             "post_at": "", "rev": 1}
        for k in LIMITS:
            if str(words.get(k) or "").strip():
                d[k], d["written"][k] = self.clean(k, words[k]), BY_PERSON
        d["slug"] = self.clean("slug", d["slug"])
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

    def edit(self, did: str, changes: dict) -> dict:
        """A person's changes. Pictures are drawn again only when something on them changed."""
        bad = set(changes) - FREE_TO_EDIT
        if bad:
            raise StudioError(f"These can't be changed: {', '.join(sorted(bad))}")
        with self.lib.lock:
            d = self.draft(did)
            if d is None:
                raise StudioError("That draft is gone.")
            before = json.dumps([d[k] for k in ("photos", "slides", "ground", "layout", "format", "headline", "second",
                                                "detail", "slug")])
            for k in LIMITS:
                if k in changes:
                    new = self.clean(k, changes[k])
                    if new != d[k]:
                        d[k] = new
                        d["written"][k] = BY_PERSON
            if "photos" in changes:
                d["photos"] = self._check_photos(changes["photos"])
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
                d["layout"] = changes["layout"] if changes["layout"] in LAYOUTS else ""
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
            after = json.dumps([d[k] for k in ("photos", "slides", "ground", "layout", "format", "headline", "second",
                                               "detail", "slug")])
            redraw = after != before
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
            d.update(seed=d["seed"] + 7, layout="", status="making", step="drawing", designer="house", problem="",
                     tried=[*d.get("tried", []), d["made_with"]][-4:], rev=d["rev"] + 1)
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
        if d["kind"] != "single":
            raise StudioError("The AI designer makes single pictures. Photo dumps and reels use the house layouts.")
        d = self.patch(did, designer="claude", status="making", step=CLAUDE_STEP,
                       problem="", rev=d["rev"] + 1)
        self.enqueue(did, "boards")
        return d

    def delete(self, did: str) -> None:
        self.lib.run("DELETE FROM drafts WHERE id=?", (did,))
        shutil.rmtree(self.boards / did, ignore_errors=True)
        self.on_change()

    # -- the background line ----------
    def enqueue(self, did: str, what: str) -> None:
        if (did, what) not in self._queue:
            self._queue.append((did, what))
        self._wake.set()

    def drain(self) -> int:
        n = 0
        while self._queue and not self._stop.is_set():
            did, what = self._queue.popleft()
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
        try:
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

    # -- words ----------
    def prompt(self, d: dict) -> tuple[str, str]:
        system = WRITE.format(what=KINDS[d["kind"]], channel=d["channel"], org=self.name, about=self.about,
                              rules=self.rules(d["channel"]))
        return system, f"BRIEF: {d['brief']}\n\nFACTS:\n{self._facts(d) or '(none)'}"

    def _words(self, d: dict) -> None:
        need = [k for k in ("headline", "caption") if not d[k]]
        if not need:
            return
        self.patch(d["id"], step="writing the words")
        system, user = self.prompt(d)
        got = self.ask(system, user)
        words = parse_words(got[0]) if got else None
        by = got[1] if got else ""
        if words is None or not self.backed(d, *words.values())[0] \
                or (d["channel"] == "x" and len(words["caption"]) > 270):
            words, by = self.plain_words(d), "a plain template (no writing model was free)"
        self.take_words(d["id"], words, by)
        if self.on_words_wanted is not None:
            self.on_words_wanted(self.draft(d["id"]), system, user)

    def plain_words(self, d: dict) -> dict:
        topic = OPENER.sub("", d["brief"]).strip().rstrip(".") or d["brief"]
        topic = topic[:1].upper() + topic[1:]
        ev = self.lib.event(d["event"])
        day = f"{date.fromisoformat(ev['day']):%d %B %Y}" if ev else ""
        return {"headline": short_headline(topic), "second": "", "detail": day,
                "caption": f"{topic}.\n\n{self.hashtags}".strip()}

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
            self._save(d)
        return changed

    def better_words(self, did: str, text: str, by: str) -> bool:
        """Claude's version arrived. It replaces the quick one unless the draft has been sent or can't be trusted."""
        d, words = self.draft(did), parse_words(text)
        if d is None or words is None or d["request"] or not self.backed(d, *words.values())[0]:
            return False
        if d["channel"] == "x" and len(words["caption"]) > 270:
            return False
        if self.take_words(did, words, by):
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
        if not p["faces"]:
            return work, None, False
        key = cleared_by(p, self.lib.event(p["event"]), consents)
        if key:
            return work, key, False
        if not safe.is_file():
            raise StudioError(f"{p['name']} has no face-safe copy.")
        return safe, None, True

    def _boards(self, d: dict) -> None:
        self.patch(d["id"], step=CLAUDE_STEP if d["designer"] == "claude" else "drawing")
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
        else:
            files, layout = self._plain(d, photos, out), "plain"
            checks.append({"level": "look", "about": "design", "says": "Drawn as a plain cover: the design pipeline "
                           "isn't installed on this computer."})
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
        if blurred:
            checks.append({"level": "ok", "about": "faces", "says": f"Faces are blurred in {blurred} photo"
                           f"{'s' if blurred != 1 else ''}: no signed permission is recorded for "
                           f"{'them' if blurred != 1 else 'it'}."})
        with self.lib.lock:
            now = self.draft(d["id"])
            if now is None or now["rev"] != d["rev"]:              # changed while drawing: the newer one is queued
                shutil.rmtree(out, ignore_errors=True)
                return
            for old in (self.boards / d["id"]).iterdir():
                if old != out and not now["request"]:
                    shutil.rmtree(old, ignore_errors=True)
            now.update(status="ready", step="", problem="", boards=boards, video=video, made_with=layout, photos=keep,
                       faces=sorted(faces), blurred=blurred)
            now["checks"] = self._word_checks(now) + checks
            self._save(now)
        self.on_change()

    def _spec(self, d: dict, photos: list[dict], ids: list[str]) -> dict:
        at = {pid: i for i, pid in enumerate(ids)}
        recent = [x["made_with"] for x in self.drafts(6) if x["id"] != d["id"] and x["made_with"] in LAYOUTS][:2]
        slides = [{"photos": [at[p] for p in s["photos"] if p in at], "words": s["words"], "second": ""}
                  for s in d["slides"]]
        return {"name": f"{d['id']}-{d['rev']}", "format": d["format"], "ground": d["ground"], "seed": d["seed"],
                "avoid": [*recent, *d.get("tried", [])], "layout": d["layout"],
                **{k: d[k] for k in ("headline", "second", "detail", "slug")},
                "photos": [{"src": str(p["src"].resolve()), "w": p["w"], "h": p["h"], "pos": p["pos"], "note": ""}
                           for p in photos], "slides": [s for s in slides if s["photos"]]}

    def _design_brief(self, d: dict) -> str:
        lines = [d["brief"], "", "Words to set, exactly:", f"Headline: {d['headline']}"]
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
                   media=[], request="", rev=d["rev"] + 1, designer="house", status="making", step="drawing")
        self.enqueue(d["id"], "boards")

    def redraw(self, did: str) -> None:
        d = self.draft(did)
        if d is not None:
            self.patch(did, status="making", step="drawing", rev=d["rev"] + 1, request="", media=[])
            self.enqueue(did, "boards")

    def status(self) -> dict:
        return {"installed": self.pipeline.installed, "version": self.pipeline.version(),
                "designer": self.pipeline.designer_problem() or "ready", "queued": len(self._queue),
                "layouts": list(LAYOUTS), "errors": self.errors[-3:]}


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
