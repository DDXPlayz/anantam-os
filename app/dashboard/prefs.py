"""Each person's command-center settings (voice engine, wake word, timings), kept on the server.

Small and boring on purpose: a JSON file next to the database, only known keys, only sane values.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ENGINES = ("chatterbox-turbo", "kokoro-82m", "browser-neural")
PRESETS = ("composed", "expressive", "urgent")
DEFAULTS = {"ttsEngine": "chatterbox-turbo", "wakePhrase": "arthur", "endpointSilenceMs": 1000,
            "expressiveness": 0.65, "voicePreset": "composed", "selectedBrowserVoice": "",
            # Wake word confidence (app/voice/wake_engine.py): a sensitivity, or exact numbers (0 = use it).
            "wakeSensitivity": "normal", "wakeActAt": 0, "wakeConfirmAt": 0, "wakeLogText": False}
WAKE_SENSITIVITY = ("low", "normal", "high")


def _clean(key: str, value):
    if key == "ttsEngine":
        return value if value in ENGINES else None
    if key == "voicePreset":
        return value if value in PRESETS else None
    if key == "wakePhrase":
        text = " ".join(str(value).lower().split())[:30]
        return text if text and all(c.isalpha() or c == " " for c in text) else None
    if key == "endpointSilenceMs":
        try:
            return max(400, min(3000, int(value)))
        except (TypeError, ValueError):
            return None
    if key == "expressiveness":
        try:
            return round(max(0.2, min(1.0, float(value))), 2)
        except (TypeError, ValueError):
            return None
    if key == "wakeSensitivity":
        return value if value in WAKE_SENSITIVITY else None
    if key in ("wakeActAt", "wakeConfirmAt"):
        try:
            v = round(float(value), 2)
        except (TypeError, ValueError):
            return None
        return v if v == 0 or 0.3 <= v <= 0.99 else None
    if key == "wakeLogText":
        return bool(value) if isinstance(value, bool) else None
    if key == "selectedBrowserVoice":
        return str(value)[:80]
    return None


class PrefStore:
    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, dict] = {}
        if path and path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    @classmethod
    def for_state(cls, state) -> PrefStore:
        db = os.environ.get("AOS_DB_PATH") or getattr(getattr(state, "settings", None), "db_path", "") or ""
        return cls(Path(db).with_name("dashboard_prefs.json") if db else None)

    def get(self, person: str) -> dict:
        return {**DEFAULTS, **self.data.get(person, {})}

    def update(self, person: str, changes: dict) -> dict:
        with self.lock:
            mine = dict(self.data.get(person, {}))
            for key, value in changes.items():
                if key in DEFAULTS and (clean := _clean(key, value)) is not None:
                    mine[key] = clean
            self.data[person] = mine
            if self.path:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
                tmp.replace(self.path)
        return self.get(person)
