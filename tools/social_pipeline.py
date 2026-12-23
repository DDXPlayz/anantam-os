r"""Install or check the social design pipeline (a private pack that is never committed here).

    python -m tools.social_pipeline install D:\Downloads\anantam-social-pipeline.zip
    python -m tools.social_pipeline check

It goes to SOCIAL_PIPELINE_DIR, or data/social-pipeline next to the database. Installing a newer pack keeps what the
old one learned (its feedback, learning and runs folders) and keeps the old pack beside it until the new one works.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from app.config import settings
from app.studio.pipeline import Pipeline

MAX_UNPACKED = 400 * 1024 * 1024
KEEPS = ("feedback", "learning", "runs")
MARK = PurePosixPath("engine/tools/house.py")


def home(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    return Path(env.get("SOCIAL_PIPELINE_DIR") or Path(env.get("AOS_DB_PATH") or "data/aos.db").parent
                / "social-pipeline")


def unpack(src: Path, into: Path) -> Path:
    """Unpack safely and return the folder that holds the pack."""
    with zipfile.ZipFile(src) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        if sum(m.file_size for m in members) > MAX_UNPACKED:
            raise ValueError("that zip is far too big to be the pipeline")
        base = next((PurePosixPath(m.filename).parents[2] for m in members
                     if PurePosixPath(m.filename).parts[-3:] == MARK.parts), None)
        if base is None:
            raise ValueError("that zip isn't the social pipeline (1.8 or newer): engine/tools/house.py is missing")
        for m in members:
            p = PurePosixPath(m.filename)
            if p.is_absolute() or ".." in p.parts or ":" in m.filename or "\\" in m.filename:
                raise ValueError(f"unsafe path in the zip: {m.filename!r}")
            if (m.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"links aren't allowed in the zip: {m.filename!r}")
            out = into / p
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as a, open(out, "wb") as b:
                shutil.copyfileobj(a, b)
    return into / base


def install(src: Path, target: Path) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        new = unpack(src, Path(tmp) / "new")
        if target.exists():
            for name in KEEPS:                              # what it learned from you outlives the version
                if (target / name).is_dir():
                    shutil.copytree(target / name, new / name, dirs_exist_ok=True)
            old = target.with_name(target.name + ".old")
            shutil.rmtree(old, ignore_errors=True)
            target.rename(old)
        shutil.move(str(new), str(target))
    return Pipeline(target, name=settings.org_name, about=settings.about).version()


def check(target: Path) -> int:
    p = Pipeline(target, name=settings.org_name, about=settings.about)
    if not p.installed:
        print(f"Not installed (looked in {target}). Run: python -m tools.social_pipeline install <zip>")
        return 1
    chrome, problem = p.browser(), p.designer_problem()
    print(f"Pipeline {p.version()} in {target}")
    print("Browser for drawing: " + ("found" if chrome else "NOT found. Install Chrome, or set CHROME to its path."))
    print("AI designer: " + (f"off, {problem}" if problem else "ready (uses your Claude plan)"))
    return 0 if chrome else 1


def main(argv: list[str]) -> int:
    from app.envfile import load_env_file
    load_env_file()
    if argv[:1] == ["check"]:
        return check(home())
    if argv[:1] == ["install"] and len(argv) == 2:
        try:
            print(f"Installed version {install(Path(argv[1]), home())}")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            print(f"Not installed: {exc}")
            return 1
        return check(home())
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
