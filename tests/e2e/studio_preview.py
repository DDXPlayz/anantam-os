"""A local preview server for the Social Studio check in tests/e2e/studio_flow.js (ADR-0020).

  python -m tests.e2e.studio_preview 8791 /tmp/studio-cookie <design pack folder>

Synthetic data only: drawn pictures stand in for photos, and nothing can be sent anywhere. The design pack is private
and not in this repository, so its installed folder is passed in; what the pack learns goes into that folder, so use
a copy. Writes a signed-in founder session cookie to the given file.
"""
from __future__ import annotations

import io
import os
import random
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import uvicorn
from PIL import Image, ImageDraw, ImageFilter

from app.api.main import AppState, Secrets, create_app
from app.config import Settings
from app.dashboard.auth import DashboardAuth
from app.wiring import build_org
from tests.test_e2e_loop import ENV


def picture(n: int) -> bytes:
    """A made-up workshop table: a wall, a bench, and a few wooden racers. Nobody in it."""
    r = random.Random(n)
    w, h = (1600, 1200) if n % 3 else (1200, 1600)
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    wall = r.choice([(176, 190, 196), (206, 196, 178), (150, 168, 160)])
    wood = r.choice([(158, 112, 70), (120, 84, 54)])
    for y in range(h):
        base, k = (wall, 1 - .35 * y / h) if y < h * .52 else (wood, .7 + .5 * (y / h - .52))
        d.line([(0, y), (w, y)], fill=tuple(int(c * k) for c in base))
    for _ in range(r.randint(2, 4)):
        x, y, s = r.randint(60, w - 520), int(h * r.uniform(.5, .8)), r.uniform(.7, 1.3)
        body = r.choice([(190, 40, 44), (235, 225, 205), (40, 60, 96), (222, 160, 40)])
        d.ellipse([x, y + 90 * s, x + 420 * s, y + 130 * s], fill=(50, 36, 26))
        d.polygon([(x, y + 80 * s), (x + 130 * s, y + 20 * s), (x + 260 * s, y), (x + 400 * s, y + 70 * s),
                   (x + 410 * s, y + 100 * s), (x, y + 100 * s)], fill=body)
        for wx in (70, 320):
            d.ellipse([x + wx * s, y + 60 * s, x + (wx + 64) * s, y + 124 * s], fill=(24, 24, 26))
            d.ellipse([x + (wx + 20) * s, y + 80 * s, x + (wx + 44) * s, y + 104 * s], fill=(170, 170, 172))
    for _ in range(6):
        x, y = r.randint(0, w - 160), r.randint(int(h * .06), int(h * .36))
        d.rectangle([x, y, x + r.randint(60, 150), y + r.randint(60, 130)],
                    fill=tuple(r.randint(70, 220) for _ in range(3)))
    im = Image.blend(im, Image.effect_noise((w, h), 60).convert("RGB"), .06).filter(ImageFilter.SHARPEN)
    exif = Image.Exif()
    exif[0x0132] = exif.get_ifd(0x8769)[0x9003] = f"2026:12:05 1{n % 6}:2{n % 10}:00"
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92, exif=exif)
    return out.getvalue()


def main(port: int, cookie_file: str, pack: str) -> None:
    os.environ.setdefault("DASHBOARD_SECRET", "preview-only-secret")
    os.environ.setdefault("AOS_SCHEDULER", "0")
    data = tempfile.mkdtemp(prefix="studio-preview-")
    env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(data, "a.db"), SOCIAL_PIPELINE_DIR=pack)
    org = build_org(Settings(), env=env)
    auth = DashboardAuth("preview-only-secret")
    app = create_app(AppState(Secrets(), org.dispatcher, outbox=org.outbox, auth=auth, org=org,
                              base_url=f"http://127.0.0.1:{port}", router=org.router))
    photos = os.path.join(data, "to-add")
    os.makedirs(photos)
    for n in range(1, 13):
        with open(os.path.join(photos, f"made-up-{n:02d}.jpg"), "wb") as f:
            f.write(picture(n))
    with open(cookie_file, "w", encoding="utf-8") as f:
        f.write(auth.make_session((org.founders() or ["founder"])[0]))
    org.dispatcher.team["telegram:400"] = "meera"            # a designer, for own_flow.js (ADR-0034)
    org.access.apply_template("meera", "designer", org.founders()[0])
    with open(cookie_file + ".designer", "w", encoding="utf-8") as f:
        f.write(auth.make_session("meera"))
    with open(cookie_file + ".photos", "w", encoding="utf-8") as f:
        f.write(photos)
    print("ready", datetime.now(timezone(timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"), flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit("usage: python -m tests.e2e.studio_preview <port> <cookie file> <design pack folder>")
    main(int(sys.argv[1]), sys.argv[2], sys.argv[3])
