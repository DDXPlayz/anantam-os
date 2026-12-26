"""Opt-in face sign-in, run on this server only (ADR-0012).

Why not Gaze's model: Gaze (github.com/OwenCope/Gaze, MIT) uses InsightFace ArcFace weights, which are for
non-commercial research only, and it is a Swift app for the Mac lock screen. We keep Gaze's ideas (a movement
prompt before unlocking, the password always works, encrypted local templates) and its look (the notch
panel and face mark, recreated in app/dashboard/login.html), and use OpenCV's own models instead:
  YuNet (face detection + 5 landmarks) and SFace (128-d face embedding), both Apache-2.0, from opencv_zoo.
Fetch them once with `python -m app.identity.face_models`.

What happens:
  enrol   signed in with a passkey or password in the last 15 minutes, consent ticked; the camera sends a
          handful of frames while the person turns their head; the averaged embedding is sealed with
          AES-GCM (vault.py) and stored. Frames are never stored and never leave this server.
  sign in only from a device the person already trusted; the browser asks for a random head-turn order,
          sends the frames; every frame must hold exactly one face that matches, and the turn must show
          real depth (see liveness below). Five misses switch face sign-in off until a strong sign-in.
  delete  the person (or a manager deleting the account) removes the template at any time.

Liveness and its limits, honestly: the check uses where the nose sits between the eyes. Turning a real
head moves the nose sideways relative to the eyes; turning or tilting a flat photo or a phone screen
does not (a flat picture keeps that ratio under rotation). So a printed photo or a still on a screen
fails. A video of the person turning their head, a good 3D mask, or a bent photo can pass. That is why
face sign-in is a convenience that also needs a trusted device, gives ordinary access only, and
passkeys stay the strong path.
"""
from __future__ import annotations

import hashlib
import os
import random
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

from app.identity.service import FACE_LOCK_AFTER, AuthError, Identity
from app.identity.vault import Sealer

MODEL_DIR = Path(os.environ.get("FACE_MODEL_DIR", "models/face"))
DETECTOR = "face_detection_yunet_2023mar.onnx"
RECOGNIZER = "face_recognition_sface_2021dec.onnx"
MATCH = 0.42            # SFace cosine; OpenCV suggests 0.363, we ask for more
FRAME_FLOOR = 0.34      # no single frame may fall below this
TURN = 0.12             # nose-between-eyes shift that counts as a turn
DEPTH = 0.28            # total swing needed across the challenge
MIN_FRAMES, MAX_FRAMES = 6, 16
MAX_FRAME_BYTES = 400_000
CHALLENGE_TTL = 45
CONSENT_TEXT = ("I choose to use face sign-in. A face template (numbers, not a photo) is made from my camera, "
                "encrypted and kept only on Anantam's own server. It is never sent to any other service or AI "
                "model. I can delete it at any time, and I can always sign in another way.")


@dataclass
class Observation:
    box: tuple[float, float, float, float]          # x, y, w, h
    right_eye: tuple[float, float]                  # the person's right eye (image left)
    left_eye: tuple[float, float]
    nose: tuple[float, float]
    score: float
    frame_width: float
    embedding: np.ndarray | None = None

    @property
    def yaw(self) -> float:
        """Nose offset from the eye midpoint, in eye-distances. Positive: the person turned to their left."""
        eye_dist = abs(self.left_eye[0] - self.right_eye[0]) or 1.0
        return (self.nose[0] - (self.left_eye[0] + self.right_eye[0]) / 2) / eye_dist


class FaceEngine(Protocol):
    name: str

    @property
    def available(self) -> bool: ...

    def analyze(self, image: bytes) -> list[Observation]: ...


class OpenCVFaceEngine:
    """YuNet + SFace through cv2 (opencv-python-headless, already a dependency)."""
    name = "opencv-sface-2021dec"

    def __init__(self, model_dir: Path = MODEL_DIR):
        self.model_dir = Path(model_dir)
        self._det = self._rec = None

    @property
    def available(self) -> bool:
        return (self.model_dir / DETECTOR).is_file() and (self.model_dir / RECOGNIZER).is_file()

    def _load(self) -> None:
        if self._det is None:
            import cv2
            from app.identity.face_models import verify_installed
            verify_installed(self.model_dir)
            self._det = cv2.FaceDetectorYN.create(str(self.model_dir / DETECTOR), "", (320, 320), 0.85, 0.3, 50)
            self._rec = cv2.FaceRecognizerSF.create(str(self.model_dir / RECOGNIZER), "")

    def analyze(self, image: bytes) -> list[Observation]:
        import cv2
        self._load()
        img = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return []
        h, w = img.shape[:2]
        if max(h, w) > 640:
            s = 640 / max(h, w)
            img = cv2.resize(img, (int(w * s), int(h * s)))
            h, w = img.shape[:2]
        self._det.setInputSize((w, h))
        _, faces = self._det.detect(img)
        out = []
        for row in faces if faces is not None else []:
            out.append(Observation(tuple(row[0:4]), (row[4], row[5]), (row[6], row[7]), (row[8], row[9]),
                                   float(row[14]), float(w)))
        if len(out) == 1:
            feat = self._rec.feature(self._rec.alignCrop(img, faces[0])).flatten().astype(np.float32)
            out[0].embedding = feat / (np.linalg.norm(feat) or 1.0)
        return out


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / ((np.linalg.norm(a) * np.linalg.norm(b)) or 1.0))


@dataclass
class LivenessResult:
    ok: bool
    reason: str
    embeddings: list[np.ndarray] = field(default_factory=list)
    swing: float = 0.0


def check_liveness(frames: list[bytes], steps: list[str], engine: FaceEngine) -> LivenessResult:
    if not MIN_FRAMES <= len(frames) <= MAX_FRAMES:
        return LivenessResult(False, f"Send {MIN_FRAMES} to {MAX_FRAMES} frames.")
    if any(len(f) > MAX_FRAME_BYTES or not f for f in frames):
        return LivenessResult(False, "A frame was empty or too large.")
    if len({hashlib.sha256(f).digest() for f in frames}) < len(frames) - 1:
        return LivenessResult(False, "The frames were identical: that looks like a still picture.")
    obs: list[Observation] = []
    for f in frames:
        found = engine.analyze(f)
        if len(found) != 1:
            why = "Keep exactly one face in view." if found else "No face found. Move closer and add light."
            return LivenessResult(False, why)
        o = found[0]
        if o.box[2] < 0.15 * o.frame_width:
            return LivenessResult(False, "Move a little closer to the camera.")
        obs.append(o)
    base = obs[0].yaw
    yaws = [o.yaw - base for o in obs]
    idx = 0
    for step in steps:
        want = 1 if step == "left" else -1
        while idx < len(yaws) and yaws[idx] * want < TURN:
            idx += 1
        if idx >= len(yaws):
            return LivenessResult(False, f"We didn't see the turn to the {step}. Turn your head, not the phone.",
                                  swing=max(yaws) - min(yaws))
    swing = max(yaws) - min(yaws)
    if swing < DEPTH:
        return LivenessResult(False, "The turn looked flat, like a photo or a screen.", swing=swing)
    return LivenessResult(True, "ok", [o.embedding for o in obs if o.embedding is not None], swing)


@dataclass
class FaceSignIn:
    identity: Identity
    engine: FaceEngine
    sealer: Sealer
    _pending: dict[str, tuple[str, list[str], str | None, float]] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.engine.available and self.sealer.ready

    def why_unavailable(self) -> str:
        if not self.engine.available:
            return "Face sign-in isn't installed on this server yet (python -m app.identity.face_models)."
        if not self.sealer.ready:
            return "Face sign-in needs IDENTITY_KEY or DASHBOARD_SECRET to encrypt templates."
        return ""

    def enrolled(self, account: str) -> dict | None:
        r = self.identity.store.one("SELECT created_at, last_used, model FROM faces WHERE account_id=?", (account,))
        return dict(r) if r else None

    def begin(self, kind: str, account: str | None = None) -> dict:
        if not self.available:
            raise AuthError(self.why_unavailable(), 503)
        now = time.time()
        for k in [k for k, v in self._pending.items() if v[3] < now]:
            self._pending.pop(k, None)
        steps = random.sample(["left", "right"], 2)
        token = secrets.token_urlsafe(16)
        self._pending[token] = (kind, steps, account, now + CHALLENGE_TTL)
        return {"token": token, "steps": steps, "frames": {"min": MIN_FRAMES, "max": MAX_FRAMES},
                "expires_in": CHALLENGE_TTL}

    def _take(self, token: str, kind: str) -> tuple[list[str], str | None]:
        item = self._pending.pop(token, None)
        if item is None or item[0] != kind or item[3] < time.time():
            raise AuthError("That face check expired. Start again.", 410)
        return item[1], item[2]

    def enroll(self, sid: str, token: str, frames: list[bytes], consent: bool, ip: str = "") -> dict:
        s = self.identity.require_strong(sid)
        account = s["account_id"]
        steps, expected = self._take(token, "enroll")
        if expected != account:
            raise AuthError("That face check belongs to another sign-in.", 403)
        if not consent:
            raise AuthError("Face sign-in needs your consent first.", 400)
        res = check_liveness(frames, steps, self.engine)
        if not res.ok or len(res.embeddings) < MIN_FRAMES:
            self.identity.audit(account, "face.enroll", account, "failed", res.reason, ip)
            raise AuthError(res.reason, 422)
        mean = np.mean(np.stack(res.embeddings), axis=0)
        mean = mean / (np.linalg.norm(mean) or 1.0)
        if min(_cos(e, mean) for e in res.embeddings) < MATCH:
            raise AuthError("The frames didn't look like one person. Try again in steady light.", 422)
        sealed = self.sealer.seal(mean.astype(np.float32).tobytes(), account)
        self.identity.store.x("INSERT OR REPLACE INTO faces(account_id, sealed, model, consent, created_at) "
                              "VALUES (?,?,?,?,?)", (account, sealed, self.engine.name, CONSENT_TEXT, time.time()))
        self.identity.store.x("UPDATE accounts SET face_failed=0 WHERE id=?", (account,))
        self.identity.audit(account, "face.enroll", account, detail=f"consent given; swing {res.swing:.2f}", ip=ip)
        return {"enrolled": True}

    def login(self, device_token: str | None, token: str, frames: list[bytes], ip: str = "") -> str:
        self.identity.throttle(f"ip:{ip}")
        steps, _ = self._take(token, "login")
        account = self.identity.device_account(device_token)
        if account is None:
            self.identity.audit("?", "auth.face", "?", "refused", "untrusted device", ip)
            raise AuthError("Face sign-in works only on a device you've trusted. Sign in with a passkey or "
                            "password once and tick 'trust this device'.", 403)
        a = self.identity.get(account)
        row = self.identity.store.one("SELECT sealed FROM faces WHERE account_id=?", (account,))
        if a is None or a["status"] != "active" or row is None:
            raise AuthError("Face sign-in isn't set up for this device's account.", 404)
        if a["face_failed"] >= FACE_LOCK_AFTER or a["locked_until"] > time.time():
            raise AuthError("Face sign-in is paused after too many misses. Use your passkey or password.", 423)
        res = check_liveness(frames, steps, self.engine)
        template = np.frombuffer(self.sealer.open(row["sealed"], account), dtype=np.float32)
        scores = [_cos(e, template) for e in res.embeddings] if res.ok else []
        if not res.ok or not scores or float(np.mean(scores)) < MATCH or min(scores) < FRAME_FLOOR:
            self.identity.store.x("UPDATE accounts SET face_failed=face_failed+1 WHERE id=?", (account,))
            detail = res.reason if not res.ok else f"no match ({float(np.mean(scores)) if scores else 0:.2f})"
            self.identity.audit(account, "auth.face", account, "failed", detail, ip)
            raise AuthError(res.reason if not res.ok else "Face not recognised. Try again or use your passkey.", 401)
        self.identity.store.x("UPDATE accounts SET face_failed=0 WHERE id=?", (account,))
        self.identity.store.x("UPDATE faces SET last_used=? WHERE account_id=?", (time.time(), account))
        self.identity.touch_device(device_token or "")
        return account

    def delete(self, account: str, by: str | None = None, ip: str = "") -> bool:
        n = self.identity.store.x("DELETE FROM faces WHERE account_id=?", (account,))
        self.identity.audit(by or account, "face.delete", account, detail="template erased", ip=ip)
        return n > 0
