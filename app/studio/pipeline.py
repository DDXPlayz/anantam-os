"""The bridge to the social design pipeline: a private pack of files that turns words and photos into finished boards.

The pack holds the brand's own designs, so it is never part of this public repository. `python -m tools.social_pipeline
install <zip>` unpacks it next to the database (or into SOCIAL_PIPELINE_DIR). Two ways to use it:

- `house(spec)`: a finished board from its house layouts in seconds. No AI, no cost.
- `design(...)`: its AI director, designer and critic make a one-off board on the founder's own Claude plan. They only
  ever see heavily blurred stand-ins for photos: the real, face-safe photos go in on this machine afterwards.

Everything runs as a separate process with a short list of environment variables, so no key of ours is ever visible
to the pack, and a paid Claude key stops an AI run before it starts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from PIL import Image, ImageFilter

from app.router.claude_lane_sdk import paid_credentials_present

SIZES = {"post": (1080, 1350), "square": (1080, 1080), "reel": (1080, 1920)}
# What every pack has. Pipeline.layouts() asks the installed one.
LAYOUTS = ("torn", "column", "strips", "arch", "table", "notice")
KEEP_ENV = ("PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PROGRAMDATA", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
            "LANG", "LC_ALL", "CHROME", "CLAUDE_CONFIG_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE",
            "NODE_EXTRA_CA_CERTS")
HOUSE_TIMEOUT = 240.0
DESIGN_TIMEOUT = 45 * 60.0


class PipelineError(RuntimeError):
    """The pipeline could not make the board. The text is for a person to read."""


class Pipeline:
    def __init__(self, root: str | Path, *, name: str, about: str, python: str = "") -> None:
        self.root, self.name, self.about = Path(root), name, about
        self.python = python or sys.executable
        self.lock = threading.Lock()                # one at a time: Chrome is heavy and the pack writes its own files
        self._standing: tuple[tuple, dict] | None = None
        self._chrome = False

    # -- what is there ----------
    @property
    def installed(self) -> bool:
        return (self.root / "engine" / "tools" / "house.py").is_file()

    def version(self) -> str:
        f = self.root / "VERSION"
        return f.read_text(encoding="utf-8").strip()[:20] if f.is_file() else ""

    def retired_names(self) -> list[str]:
        try:
            got = json.loads((self.root / "config" / "brand.json").read_text(encoding="utf-8")).get("retired_names", [])
        except (OSError, ValueError):
            return []
        return [str(n) for n in got if str(n).strip()]

    def browser(self) -> bool:
        """Is there a browser to draw with? Asks the pack's own finder, so the answer matches what will happen."""
        if not self.installed:
            return False
        if self._chrome:                             # once found it is taken as there; "no" is asked again
            return True
        code = "import sys; sys.path.insert(0, 'engine/tools'); import render; print(render.find_chrome() or '')"
        try:
            r = subprocess.run([self.python, "-X", "utf8", "-c", code], cwd=self.root, env=self._env(),  # noqa: S603
                               capture_output=True, text=True, encoding="utf-8", timeout=30)
        except (OSError, subprocess.SubprocessError):
            return False
        self._chrome = bool(r.stdout.strip())
        return self._chrome

    @staticmethod
    def _env() -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k.upper() in KEEP_ENV}

    def _name_it(self) -> None:
        """The organisation's name has one home (app/config.py): copy it into the pack before every run."""
        f = self.root / "config" / "brand.json"
        try:
            brand = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            brand = {}
        if brand.get("name") != self.name or brand.get("about") != self.about:
            brand.update(name=self.name, about=self.about)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(brand, indent=2, ensure_ascii=False), encoding="utf-8")

    # -- house layouts ----------
    def house(self, spec: dict, outdir: Path) -> dict:
        """{"layout", "files": [Path], "rules": [{"rule", "board", "says", "hard"}]}"""
        if not self.installed:
            raise PipelineError("the design pipeline isn't installed")
        outdir.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self._name_it()
            f = outdir / "spec.json"
            f.write_text(json.dumps(spec), encoding="utf-8")
            try:
                r = subprocess.run([self.python, "-X", "utf8", str(self.root / "engine" / "tools" / "house.py"),  # noqa: S603
                                    str(f.resolve()), str(outdir.resolve())], cwd=self.root, env=self._env(),
                                   capture_output=True, text=True, encoding="utf-8", timeout=HOUSE_TIMEOUT)
            except subprocess.TimeoutExpired as exc:
                raise PipelineError("drawing the board took too long") from exc
            finally:
                f.unlink(missing_ok=True)
                self._sweep(f"house-{re.sub(r'[^a-z0-9-]', '', str(spec.get('name', '')).lower())}")
        got = _last_json(r.stdout)
        if not got.get("ok"):
            raise PipelineError(str(got.get("error") or (r.stderr or "no answer").strip()[-300:]))
        return {"layout": got.get("layout", ""), "files": [Path(p) for p in got["files"]],
                "rules": got.get("rules", []), "why": got.get("why") or {}, "measure": got.get("measure") or {}}

    def _sweep(self, stem: str) -> None:
        """The page it drew from points at photos of children: it goes as soon as the picture exists."""
        for f in (self.root / "engine" / "posts").glob(f"{stem}.*"):
            f.unlink(missing_ok=True)

    # -- the AI designer ----------
    def designer_problem(self) -> str | None:
        """Why the AI designer can't run now, or None."""
        if not self.installed:
            return "the design pipeline isn't installed"
        found = paid_credentials_present()
        if found:
            return f"{' and '.join(found)} is set: it would bill the paid API instead of your Claude plan"
        try:
            import claude_agent_sdk  # noqa: F401
        except ImportError:
            return "the Claude part isn't installed here (requirements-claude.txt)"
        return None

    def design(self, *, run_id: str, brief: str, fmt: str, photos: list[dict], outdir: Path, max_usd: float = 3.0
               ) -> dict:
        """One board from the AI designer. photos: [{"src": Path to the face-safe file, "w", "h", "what"}].
        Returns {"files", "approved", "score", "says", "cost_usd", "rules"}; the caller decides what to do with it."""
        problem = self.designer_problem()
        if problem:
            raise PipelineError(problem)
        w, h = SIZES[fmt]
        slot = self.root / "engine" / "assets" / "photos" / "run"
        with self.lock:
            self._name_it()
            shutil.rmtree(slot, ignore_errors=True)
            slot.mkdir(parents=True)
            try:
                listed = []
                for i, p in enumerate(photos, 1):
                    proxy(p["src"], slot / f"P{i}.jpg")
                    listed.append({"id": f"P{i}", "src": f"../assets/photos/run/P{i}.jpg", "w": p["w"], "h": p["h"],
                                   "what": str(p.get("what", ""))[:200]})
                run_dir = self.root / "runs" / run_id
                run_dir.mkdir(parents=True, exist_ok=True)
                (run_dir / "photos.json").write_text(json.dumps(listed), encoding="utf-8")
                (run_dir / "brief.txt").write_text(brief, encoding="utf-8")
                try:
                    r = subprocess.run(  # noqa: S603
                        [self.python, "-X", "utf8", str(self.root / "ai" / "run.py"), brief, "--kind", fmt,
                         "--rounds", "1", "--run-id", run_id, "--photos", str(run_dir / "photos.json"),
                         "--max-usd", str(max_usd)], cwd=self.root, env=self._env(), capture_output=True, text=True,
                        encoding="utf-8", timeout=DESIGN_TIMEOUT)
                except subprocess.TimeoutExpired as exc:
                    raise PipelineError("the AI designer took too long and was stopped") from exc
                try:
                    state = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise PipelineError((r.stderr or r.stdout or "no answer").strip()[-300:]) from exc
                page = str(state.get("page") or "")
                if state.get("tampered") or not page:
                    raise PipelineError(str(state.get("outcome") or "the designer made nothing usable")[:300])
                for i, p in enumerate(photos, 1):                     # the real pictures, on this machine only
                    shutil.copyfile(p["src"], slot / f"P{i}.jpg")
                files = self._draw(page, w, h, "R" + re.sub(r"[^A-Z0-9]", "", run_id.upper()), outdir)
            finally:
                shutil.rmtree(slot, ignore_errors=True)
        crit = state.get("final_critique") or {}
        return {"files": files, "why": {}, "measure": {}, "approved": bool(state.get("approved")),
                "score": crit.get("score_with_photos") or crit.get("score"),
                "says": str(crit.get("one_line") or state.get("outcome") or "")[:300],
                "cost_usd": state.get("cost_usd"), "rules": []}

    def _draw(self, page: str, w: int, h: int, prefix: str, outdir: Path) -> list[Path]:
        engine = (self.root / "engine").resolve()
        f = (engine / page).resolve()
        if engine not in f.parents or not f.is_file():
            raise PipelineError("the designer's page is missing")
        r = subprocess.run([self.python, "-X", "utf8", str(engine / "tools" / "render.py"), str(f), str(w),  # noqa: S603
                            str(h), "1", prefix], cwd=engine, env=self._env(), capture_output=True, text=True,
                           encoding="utf-8", timeout=HOUSE_TIMEOUT)
        made = engine / "out" / f"{prefix}.png"
        if r.returncode != 0 or not made.is_file():
            raise PipelineError(f"drawing the designer's page failed: {(r.stderr or '').strip()[-200:]}")
        outdir.mkdir(parents=True, exist_ok=True)
        return [Path(shutil.move(str(made), str(outdir / made.name)))]

    # -- learning ----------
    def _tool(self, name: str, *args: str) -> subprocess.CompletedProcess | None:
        """One of the pack's own small commands, or None when this pack doesn't have it or it could not run."""
        tool = self.root / "pipeline" / name
        if not tool.is_file():
            return None
        try:
            return subprocess.run([self.python, "-X", "utf8", str(tool), *args], cwd=self.root,  # noqa: S603
                                  env=self._env(), capture_output=True, text=True, encoding="utf-8", timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None

    def feedback(self, post: str, verdict: str, words: str, changed: str = "") -> bool:
        """The person's own verdict, in the pack's feedback log, where its next design brief reads it."""
        extra = ["--changed", changed] if changed else []
        r = self._tool("feedback.py", "record", f"--post={post}", "--verdict", verdict, f"--words={words or verdict}",
                       "--scope", "one-time", "--confidence", "high", *extra)
        return r is not None and r.returncode == 0

    def review(self, post: str, verdict: str, words: str, *, score: int | None = None, always: bool = False,
               about: str = "") -> list[str]:
        """A verdict with everything the pack can learn from. Returns what it says it learned, in its own words."""
        args = ["record", f"--post={post}", "--verdict", verdict, f"--words={words}", "--confidence", "high",
                "--scope", "general" if always else "one-time"]
        args += ["--score", str(score)] if score is not None else []
        args += [f"--about={about}"] if about else []
        if always and not about:                     # the pack wants every standing rule checked by code or by a person
            args += ["--not-checkable", "said in the studio in the owner's own words; a person checks it by eye"]
        return self._said(self._tool("feedback.py", *args))

    def settle(self, about: str, keep: str, words: str) -> list[str]:
        """Two of the owner's rules disagree: which one holds."""
        return self._said(self._tool("feedback.py", "settle", f"--about={about}", "--keep", keep, f"--words={words}"))

    @staticmethod
    def _said(r: subprocess.CompletedProcess | None) -> list[str]:
        if r is None:
            raise PipelineError("the installed design pipeline can't take reviews: install version 1.9 or newer")
        if r.returncode != 0:
            raise PipelineError("the design pipeline didn't save it: "
                                + " ".join((r.stdout + r.stderr).split())[-300:])
        return [m.strip() for m in re.findall(r"^\s*learned: (.+)$", r.stdout, re.M)]

    def standing(self) -> dict:
        """Where every design stands and what has been learned: {"designs": {...}, "lessons": {...}}. Both are worked
        out by the pack from its feedback log, so this is read again whenever that log or the pack changes."""
        stamp = tuple(f.stat().st_mtime_ns if f.is_file() else 0 for f in (
            self.root / "VERSION", self.root / "feedback" / "FEEDBACK_LOG.md",
            self.root / "pipeline" / "directions.py"))
        if self._standing is not None and self._standing[0] == stamp:
            return self._standing[1]
        out = {"designs": _json(self._tool("directions.py", "--json")),
               "lessons": _json(self._tool("learn.py", "--json")).get("lessons") or {}}
        self._standing = (stamp, out)
        return out

    def planned(self) -> list[str]:
        """Designs this pack draws only when an idea asks for them (2.0 and newer)."""
        tools = self.root / "engine" / "tools"
        return [name for name, f in (("turn", "turn.py"), ("pass", "admit.py")) if (tools / f).is_file()]

    def layouts(self) -> list[str]:
        """The ready-made designs this pack can draw."""
        known = self.standing()["designs"] if self.installed else {}
        got = [k.split(":", 1)[1] for k in known if k.startswith("layout:")]
        return [k for k in got if re.fullmatch(r"[a-z]{2,20}", k)] or list(LAYOUTS)


def _json(r: subprocess.CompletedProcess | None) -> dict:
    try:
        got = json.loads(r.stdout) if r is not None and r.returncode == 0 else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def proxy(src: str | Path, dst: Path) -> None:
    """A stand-in that keeps the shape and colours of a photo and shows nobody."""
    img = Image.open(src).convert("RGB")
    w, h = img.size
    k = 1200 / max(w, h)
    tiny = img.resize((max(1, w * 14 // max(w, h)), max(1, h * 14 // max(w, h))), Image.BOX)
    big = tiny.resize((max(1, int(w * k)), max(1, int(h * k))), Image.BICUBIC)
    big.filter(ImageFilter.GaussianBlur(12)).save(dst, "JPEG", quality=70)


def _last_json(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, dict):
            return got
    return {}
