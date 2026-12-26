"""Test doubles for sign-in: a face engine that reads scripted frames, and a software passkey.

FakeFaceEngine frames are JSON: {"faces": [{"yaw": 0.2, "emb": [..128 numbers..], "w": 200}]}. The engine turns the
yaw into eye and nose positions, so face.py's real liveness code runs on them.
SoftPasskey makes real WebAuthn registration and sign-in responses (ES256, "none" attestation), so the server's
py_webauthn checks run unchanged.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os

import cbor2
import numpy as np
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.identity.face import Observation


class FakeFaceEngine:
    name = "fake-test-engine"
    available = True

    def analyze(self, image: bytes) -> list[Observation]:
        data = json.loads(image.decode())
        out = []
        for f in data.get("faces", []):
            eye = 60.0
            cx = 320.0
            nose_x = cx + f.get("yaw", 0.0) * eye
            o = Observation((cx - 100, 100, f.get("w", 200), 220), (cx - eye / 2, 180), (cx + eye / 2, 180),
                            (nose_x, 220), 0.99, 640.0)
            out.append(o)
        if len(out) == 1 and "emb" in data["faces"][0]:
            e = np.asarray(data["faces"][0]["emb"], dtype=np.float32)
            out[0].embedding = e / (np.linalg.norm(e) or 1.0)
        return out


def person_vector(seed: int) -> list[float]:
    return np.random.default_rng(seed).normal(size=128).tolist()


def frames(vec: list[float], yaws: list[float], noise: float = 0.05, seed: int = 1, faces: int = 1) -> list[bytes]:
    rng = np.random.default_rng(seed)
    out = []
    for i, y in enumerate(yaws):
        v = (np.asarray(vec) + rng.normal(scale=noise, size=128)).tolist()
        fs = [{"yaw": y, "emb": v, "i": i}] * faces
        out.append(json.dumps({"faces": fs, "i": i}).encode())
    return out


def turn(steps: list[str]) -> list[float]:
    """A real head turn: centre, the first way, centre, the second way, centre."""
    first = 0.35 if steps[0] == "left" else -0.35
    return [0.0, first / 2, first, first / 2, 0.0, -first / 2, -first, -first / 2, 0.0]


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class SoftPasskey:
    def __init__(self, rp_id: str, origin: str):
        self.rp_id, self.origin = rp_id, origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(16)
        self.count = 0
        self.user_handle = b""

    def _cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def create(self, options: dict) -> dict:
        self.user_handle = unb64u(options["user"]["id"])
        client = json.dumps({"type": "webauthn.create", "challenge": options["challenge"],
                             "origin": self.origin, "crossOrigin": False}).encode()
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x45]) + (0).to_bytes(4, "big")
                + bytes(16) + len(self.cred_id).to_bytes(2, "big") + self.cred_id + self._cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(client), "attestationObject": b64u(att),
                             "transports": ["internal"]}, "clientExtensionResults": {}}

    def get(self, options: dict, origin: str | None = None) -> dict:
        self.count += 1
        client = json.dumps({"type": "webauthn.get", "challenge": options["challenge"],
                             "origin": origin or self.origin, "crossOrigin": False}).encode()
        auth = hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x05]) + self.count.to_bytes(4, "big")
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(client), "authenticatorData": b64u(auth),
                             "signature": b64u(sig), "userHandle": b64u(self.user_handle)},
                "clientExtensionResults": {}}
