r"""The wake service: always listening on the PC, acting only when the gate says Arthur was really called.

    python -m app.desktop.service [--config D:\Projects\anantam-os\desktop\arthur-desktop.json]

States: off (mic off, device closed) -> idle (energy gate only) -> hearing (a phrase; the wake engine runs) ->
maybe ("did you call me?", between confirm_at and act_at) -> awake (collecting the command) -> idle.
The tray app reads a local API on 127.0.0.1 with a per-install token (so web pages can't reach it):

  GET  /status            mic, state, engine, thresholds, level
  GET  /events            server-sent events: state, wake, maybe, utterance, timeout, mic, error
  POST /mic               {"on": bool}      the privacy switch; off closes the microphone
  POST /listen            push-to-talk (the hotkey): the next phrase is a command, no wake word needed
  POST /confirm           {"answer": "yes"|"no"} for "did you call me?"
  POST /speaking          {"on": bool}      Arthur is talking: ignore hits (his own voice)
  GET  /utterance/<id>    the command as WAV, handed over once and then forgotten
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import sys
import threading
import time
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue

from app.desktop.audio import Segmenter, wav_bytes
from app.desktop.wake_api import ACT, CONFIRM, EngineUnavailable, load_detector, make_gate

log = logging.getLogger("arthur.wake")

DEFAULTS = {
    "phrase": "arthur", "port": 8765, "mic_on": True, "act_at": 0.80, "confirm_at": 0.55,
    "endpoint_ms": 700, "min_rms": 300, "followup_s": 6.0, "maybe_s": 4.0, "vosk_model": "", "device": None,
}


def load_config(path: Path | None) -> dict:
    cfg = dict(DEFAULTS)
    if path and path.exists():
        try:
            cfg.update(json.loads(path.read_text(encoding="utf-8-sig")).get("wake", {}))
        except (ValueError, AttributeError):
            log.warning("could not read %s; using defaults", path)
    return cfg


def save_mic(path: Path | None, on: bool) -> None:
    """Remember the privacy switch across restarts (off stays off after a reboot)."""
    if not path:
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    except ValueError:
        data = {}
    data.setdefault("wake", {})["mic_on"] = bool(on)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class WakeService:
    """The state machine, free of threads and devices so it can be tested with recorded frames."""

    def __init__(self, cfg: dict, detector=None, engine: str = "", gate=None, clock=time.monotonic):
        self.cfg, self.detector, self.engine, self.clock = cfg, detector, engine or "none", clock
        self.gate = gate or make_gate(cfg["act_at"], cfg["confirm_at"])
        self.seg = Segmenter(endpoint_ms=int(cfg["endpoint_ms"]), min_rms=float(cfg["min_rms"]))
        self.mic_on = bool(cfg["mic_on"])
        self.state = "idle" if self.mic_on else "off"
        self.speaking = False
        self.listeners: list[Queue] = []
        self.utterances: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.RLock()
        self._audio = bytearray()
        self._send_this = False         # the phrase that woke Arthur also holds the command
        self._skip_current = False      # the phrase that woke Arthur was only the name
        self._last_phrase = b""         # the phrase that just ended, for engines that decide after the pause
        self._maybe_audio, self._maybe_said = b"", ""     # the phrase that made Arthur ask "Did you call me?"
        # Vosk (has flush) only runs during phrases, to keep idle CPU near zero; the voice thread's engines do their
        # own endpointing and hear every frame.
        self._phrase_fed = detector is None or hasattr(detector, "flush")
        self._deadline = 0.0            # follow-up window (awake) or "did you call me?" window (maybe)
        self.last_hit: dict | None = None
        self._frames = 0
        self.notice = ""               # the last problem worth telling the founder (no mic, no engine)

    # -- events -------------------------------------------------------------------------
    def emit(self, kind: str, **data) -> None:
        if kind == "error":
            self.notice = data.get("message", "")      # kept, so a tray that connects later still sees it
        elif kind == "mic" and data.get("on") is False:
            self.notice = ""
        event = {"type": kind, "state": self.state, "at": time.time(), **data}
        for q in list(self.listeners):
            q.put(event)

    def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.emit("state")

    def status(self) -> dict:
        return {"mic": self.mic_on, "state": self.state, "engine": self.engine, "speaking": self.speaking,
                "act_at": self.cfg["act_at"], "confirm_at": self.cfg["confirm_at"], "phrase": self.cfg["phrase"],
                "level": round(self.seg.level), "last_hit": self.last_hit, "notice": self.notice}

    # -- controls -----------------------------------------------------------------------
    def set_mic(self, on: bool) -> None:
        with self._lock:
            self.mic_on = bool(on)
            self._audio.clear()
            self.seg.speaking = False
            self._set("idle" if on else "off")
            self.emit("mic", on=self.mic_on)

    def listen_now(self) -> bool:
        """Push-to-talk: the next phrase is the command."""
        with self._lock:
            if not self.mic_on:
                return False
            self._wake(None)
            return True

    def confirm(self, answer: str) -> None:
        with self._lock:
            if self.state != "maybe":
                return
            fn = getattr(self.gate, "answer", None) or getattr(self.gate, "answer_confirm", None)
            if fn is not None and fn(answer) == ACT:
                self._confirmed()
            else:
                self._set("idle")

    def _confirmed(self) -> None:
        """The founder said yes to "Did you call me?": send the command they gave with the name, if any."""
        audio, said = self._maybe_audio, self._maybe_said
        self._maybe_audio, self._maybe_said = b"", ""
        self._wake(None, engine="confirmed")
        if audio and _has_words(said) and not self.seg.speaking:
            self._audio = bytearray(audio)
            self._hand_over()

    def set_speaking(self, on: bool) -> None:
        self.speaking = bool(on)

    # -- audio ----------------------------------------------------------------------------
    def tick(self) -> None:
        """Called every frame and by the timer: close windows that ran out."""
        now = self.clock()
        if self.state == "awake" and not self.seg.speaking and now > self._deadline:
            self._set("idle")
            self.emit("timeout")
        elif self.state == "maybe" and now > self._deadline:
            self._set("idle")

    def process(self, frame: bytes) -> None:
        with self._lock:
            if not self.mic_on:
                return
            for ev in self.seg.feed(frame):
                if ev[0] == "start":
                    self._audio = bytearray(b"".join(ev[1]))
                    if self.state in ("idle", "maybe"):
                        self._set("hearing" if self.state == "idle" else "maybe")
                        if self._phrase_fed:
                            self._reset_detector()
                            for f in ev[1]:
                                self._detect(f)
                elif ev[0] == "frame":
                    self._audio += frame
                    self._frames += 1
                    if self.state == "awake" and self._frames % 5 == 0:
                        self.emit("level", level=round(self.seg.level))     # the notch's orb moves with the voice
                    if self.state in ("hearing", "maybe") and self._phrase_fed:
                        self._detect(frame)
                else:
                    self._phrase_end()
            if not self._phrase_fed and self.state != "awake":
                self._detect(frame)       # engines with their own endpointing hear everything (openWakeWord, STT)
            self.tick()

    def _reset_detector(self) -> None:
        if self.detector is not None:
            self.detector.reset()

    def _detect(self, frame: bytes) -> None:
        if self.detector is None:
            return
        self._judge(self.detector.accept(frame))

    def _judge(self, hit) -> None:
        if hit is None or self.state in ("awake", "off"):
            return                                # (idle is fine: some engines decide just after the pause)
        self.last_hit = {"phrase": getattr(hit, "phrase", ""), "confidence": round(float(hit.confidence), 3),
                         "engine": getattr(hit, "engine", self.engine), "transcript": getattr(hit, "transcript", "")}
        was_maybe = self.state == "maybe"
        decision = self.gate.decide(hit, arthur_speaking=self.speaking)
        log.info("wake score %.2f -> %s", hit.confidence, decision)
        if decision == ACT and was_maybe and _is_answer(hit):
            self._confirmed()                     # a spoken "yes" to "Did you call me?"
        elif decision == ACT:
            self._wake(hit)
        elif decision == CONFIRM:
            self._maybe_audio = bytes(self._audio or self._last_phrase)
            self._maybe_said = str(_get(hit, "transcript") or "")
            self._deadline = self.clock() + float(self.cfg["maybe_s"])
            self.state = "maybe"
            self.emit("maybe", confidence=self.last_hit["confidence"])

    def _wake(self, hit, engine: str = "hotkey") -> None:
        said_more = bool(hit is not None and _has_words(_get(hit, "transcript")))
        in_phrase = self.seg.speaking
        self._send_this = said_more and in_phrase           # "Arthur, what's on today": send this phrase
        self._skip_current = in_phrase and not said_more     # "Arthur." then a pause: the command comes next
        self._deadline = self.clock() + float(self.cfg["followup_s"])
        self.state = "awake"
        self.emit("wake", confidence=1.0 if hit is None else round(float(_get(hit, "confidence")), 3),
                  engine=engine if hit is None else _get(hit, "engine") or self.engine,
                  said=_get(hit, "transcript") if hit is not None else "")
        if not in_phrase:
            if said_more and (self._audio or self._last_phrase):   # decided after the pause: the phrase is done
                self._audio = self._audio or bytearray(self._last_phrase)
                self._hand_over()
            else:
                self._audio.clear()

    def _phrase_end(self) -> None:
        if self.state in ("hearing", "maybe") and self.detector is not None and hasattr(self.detector, "flush"):
            self._judge(self.detector.flush())       # engines that only decide at a pause (Vosk)
        if self.state == "awake":
            if self._skip_current:
                self._skip_current = False
                self._deadline = self.clock() + float(self.cfg["followup_s"])
            elif self._audio:
                self._hand_over()
                return
        elif self.state == "hearing":
            self._set("idle")
        self._last_phrase = bytes(self._audio)     # engines that decide a moment after the pause still get it
        self._audio.clear()

    def _hand_over(self) -> None:
        uid = uuid.uuid4().hex[:12]
        self.utterances[uid] = wav_bytes(bytes(self._audio))
        while len(self.utterances) > 3:
            self.utterances.popitem(last=False)
        seconds = round(len(self._audio) / 32000, 2)
        self._audio.clear()
        self._send_this = False
        self._set("idle")
        self.emit("utterance", id=uid, seconds=seconds)

    def take_utterance(self, uid: str) -> bytes | None:
        with self._lock:
            return self.utterances.pop(uid, None)


def _get(hit, name: str):
    return hit.get(name) if isinstance(hit, dict) else getattr(hit, name, "")


ANSWERS = {"yes", "yeah", "yep", "yup", "haan", "ha", "han", "sure", "ok", "okay", "correct", "right", "no", "nope",
           "nahi"}


def _is_answer(hit) -> bool:
    """A short yes/no reply to "Did you call me?" rather than a command."""
    words = str(_get(hit, "transcript") or "").lower().replace(",", " ").replace(".", " ").split()
    return _get(hit, "position") == "followup" and 0 < len(words) <= 3 and words[0] in ANSWERS


def _has_words(text) -> bool:
    return bool(str(text or "").replace("[unk]", "x").strip())


# -- the local API ------------------------------------------------------------------------
def make_handler(svc: WakeService, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ArthurWake/1"

        def log_message(self, fmt, *args):   # noqa: A002 - keep requests out of the console
            log.debug(fmt, *args)

        def _ok(self) -> bool:
            if secrets.compare_digest(self.headers.get("X-Arthur-Token", ""), token):
                return True
            self._send(403, {"error": "token"})
            return False

        def _send(self, code: int, body, kind: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return {}

        def do_GET(self):  # noqa: N802
            if not self._ok():
                return
            if self.path == "/status":
                return self._send(200, svc.status())
            if self.path.startswith("/utterance/"):
                wav = svc.take_utterance(self.path.rsplit("/", 1)[-1])
                return self._send(200, wav, "audio/wav") if wav else self._send(404, {"error": "gone"})
            if self.path == "/events":
                return self._events()
            self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if not self._ok():
                return
            body = self._body()
            if self.path == "/mic":
                on = bool(body.get("on"))
                svc.set_mic(on)
                svc.on_mic(on)
            elif self.path == "/listen":
                if not svc.listen_now():
                    return self._send(409, {"error": "The microphone is off."})
            elif self.path == "/confirm":
                svc.confirm(str(body.get("answer", "")))
            elif self.path == "/speaking":
                svc.set_speaking(bool(body.get("on")))
            else:
                return self._send(404, {"error": "not found"})
            self._send(200, svc.status())

        def _events(self) -> None:
            q: Queue = Queue()
            svc.listeners.append(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(f"data: {json.dumps({'type': 'hello', **svc.status()})}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        ev = q.get(timeout=15)
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                    except Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                svc.listeners.remove(q)
    return Handler


def serve(svc: WakeService, token: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(svc, token))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="arthur-api").start()
    return httpd


def lower_priority() -> None:
    """Idle listening should never slow the PC down."""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
        else:
            os.nice(5)
    except Exception as exc:  # noqa: BLE001
        log.debug("could not lower priority: %s", exc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Arthur's always-on wake service")
    ap.add_argument("--config", type=Path, default=None)
    ap.add_argument("--token-file", type=Path, default=None, help="where the tray app reads the API token")
    ap.add_argument("--exit-with-stdin", action="store_true",
                    help="stop when the tray app goes away (it holds our stdin open)")
    ap.add_argument("--check", action="store_true", help="show the wake engine and microphone, then exit")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    cfg = load_config(args.config)
    token = os.environ.get("ARTHUR_WAKE_TOKEN") or secrets.token_urlsafe(24)
    if args.token_file:
        args.token_file.write_text(token, encoding="utf-8")
    try:
        detector, engine = load_detector(cfg["phrase"], cfg.get("vosk_model") or "")
    except EngineUnavailable as exc:
        detector, engine = None, "none"
        log.warning("no wake engine: %s. Push-to-talk (the hotkey) still works.", exc)
    if args.check:
        return _check(cfg, engine)
    score_log = cfg.get("score_log") or str(Path(__file__).resolve().parents[2] / "data" / "wake-scores.jsonl")
    Path(score_log).parent.mkdir(parents=True, exist_ok=True)
    gate = make_gate(cfg["act_at"], cfg["confirm_at"], detector=detector, log_path=score_log)
    svc = WakeService(cfg, detector, engine, gate=gate)
    lower_priority()
    from app.desktop.audio import MicSource
    mic = MicSource(svc.process, device=cfg.get("device"))

    def on_mic(on: bool) -> None:
        save_mic(args.config, on)
        try:
            mic.start() if on else mic.stop()
        except Exception as exc:  # noqa: BLE001 - no microphone, or Windows privacy settings block it
            svc.emit("error", message=f"Microphone: {exc}")
    svc.on_mic = on_mic
    serve(svc, token, int(cfg["port"]))
    stop = threading.Event()
    if args.exit_with_stdin:
        def watch_parent() -> None:
            while sys.stdin.buffer.read(1):     # nothing is ever sent; EOF means the tray app has gone
                pass
            stop.set()
        threading.Thread(target=watch_parent, daemon=True, name="arthur-parent").start()
    if svc.mic_on:
        on_mic(True)
    if detector is None and not svc.notice:
        svc.emit("error", message="No wake engine yet. Use the hotkey to talk.")
    log.info("wake service on 127.0.0.1:%s, engine %s, mic %s", cfg["port"], engine, "on" if svc.mic_on else "off")
    try:
        while not stop.is_set():
            time.sleep(0.25)
            svc.tick()
    except KeyboardInterrupt:
        pass
    mic.stop()
    return 0


def _check(cfg: dict, engine: str) -> int:
    print(f"wake engine: {engine}")
    try:
        import sounddevice as sd
        dev = sd.query_devices(cfg.get("device"), "input")
        print(f"microphone: {dev['name']}")
    except Exception as exc:  # noqa: BLE001
        print(f"microphone: NOT AVAILABLE ({exc}). Check Settings > Privacy & security > Microphone.")
        return 2
    return 0 if engine != "none" else 1


WakeService.on_mic = lambda self, on: None     # replaced by main(); tests run without a device


if __name__ == "__main__":
    raise SystemExit(main())
