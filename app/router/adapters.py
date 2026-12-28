"""Provider adapters for the router. All four free providers speak the OpenAI chat format.

Keys come from the environment only. Model ids are defaults to re-check in week 0
(providers rename models); override any of them with MODEL_<ROUTE> env vars, e.g.
MODEL_GROQ_LARGE=openai/gpt-oss-120b.

The paid Anthropic API has no adapter on purpose: the router can never reach it.
"""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from typing import Any
from collections.abc import Callable

import httpx

from app.router.policy import Route


class ProviderError(Exception):
    """Any non-success from a provider. The router counts it as a failure and falls back."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after          # set on 429: the router rests the route this long


# What providers tell us about their limits, measured from response headers (Issue 24).
# provider -> {"requests_left", "tokens_left", "requests_limit", "tokens_limit", "seen_at"}
OBSERVED_LIMITS: dict[str, dict] = {}

_HEADER_MAP = {"x-ratelimit-remaining-requests": "requests_left", "x-ratelimit-remaining-tokens": "tokens_left",
               "x-ratelimit-limit-requests": "requests_limit", "x-ratelimit-limit-tokens": "tokens_limit"}


def observe(provider: str, response: httpx.Response) -> None:
    seen = {}
    for header, key in _HEADER_MAP.items():
        v = response.headers.get(header)
        if v is not None and v.replace(".", "", 1).isdigit():
            seen[key] = int(float(v))
    if seen:
        from datetime import datetime, timezone
        seen["seen_at"] = datetime.now(timezone.utc).isoformat()
        OBSERVED_LIMITS[provider] = {**OBSERVED_LIMITS.get(provider, {}), **seen}


def _error(provider: str, response: httpx.Response) -> ProviderError:
    retry = None
    if response.status_code == 429:
        try:
            retry = float(response.headers.get("retry-after", "60"))
        except ValueError:
            retry = 60.0
    return ProviderError(f"{provider}: HTTP {response.status_code}", retry_after=retry)


@dataclass
class Provider:
    name: str
    base_url: str
    key_env: str


PROVIDERS = {
    "groq": Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": Provider("openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "gemini": Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
                       "GEMINI_API_KEY"),
    # {account} is filled from CLOUDFLARE_ACCOUNT_ID
    "cloudflare": Provider("cloudflare", "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
                           "CLOUDFLARE_API_TOKEN"),
    # Extra free tiers (ADR-0002): public data only until their data terms are checked.
    "cerebras": Provider("cerebras", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY"),
    "mistral": Provider("mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    # Optional self-hosted FreeLLMAPI pool (ADR-0002). {freellmapi} is filled from FREELLMAPI_URL.
    # It can't promise which upstream sees a request, so it only ever gets public data.
    "freellmapi": Provider("freellmapi", "{freellmapi}", "FREELLMAPI_KEY"),
}

DEFAULT_MODEL_IDS = {
    "groq-large": "openai/gpt-oss-120b",
    "gemini-flash": "gemini-flash-latest",        # an alias: 2.5 was closed to new accounts
    "cf-small": "@cf/meta/llama-3.1-8b-instruct-fp8-fast",
    "openrouter-free": "openrouter/free",
    "cerebras-large": "gpt-oss-120b",
    "mistral-small": "mistral-small-latest",
    "freellmapi-pool": "auto",
    "groq-whisper": "whisper-large-v3-turbo",
    "cf-whisper": "@cf/openai/whisper-large-v3-turbo",
}

PAID_PROVIDERS = {"anthropic_api"}

# Embedding models (the "embed" capability, ADR-0030). Not the routes' chat models: override with EMBED_MODEL_<ROUTE>,
# e.g. EMBED_MODEL_CORE_CPU=nomic-embed-text. Keep every local route on the same model, so their vectors compare.
DEFAULT_EMBED_MODELS = {
    "cf-small": "@cf/baai/bge-base-en-v1.5",
    "core-cpu": "nomic-embed-text",
    "pc-worker": "nomic-embed-text",
}
EMBED_MAX_TEXTS = 64            # texts in one call
EMBED_CHARS = 2000              # of each text: memory records are short; this keeps a call small
# Some models want to be told which side of a search a text is on (their model cards).
EMBED_PREFIXES = {
    "nomic": {"query": "search_query: ", "document": "search_document: "},
    "bge": {"query": "Represent this sentence for searching relevant passages: ", "document": ""},
}


def embed_model(route: Route, env: dict[str, str]) -> str:
    override = env.get("EMBED_MODEL_" + route.name.upper().replace("-", "_"))
    return override or DEFAULT_EMBED_MODELS.get(route.name, "nomic-embed-text")


def _embed_inputs(model: str, payload: dict[str, Any]) -> list[str]:
    texts = payload.get("embed")
    if not isinstance(texts, list) or not texts or len(texts) > EMBED_MAX_TEXTS or \
            not all(isinstance(t, str) for t in texts):
        raise ProviderError(f"embed: 1 to {EMBED_MAX_TEXTS} texts")
    side = "query" if payload.get("task") == "query" else "document"
    prefix = next((p[side] for name, p in EMBED_PREFIXES.items() if name in model.lower()), "")
    return [prefix + (" ".join(t.split())[:EMBED_CHARS] or "-") for t in texts]


def _vectors(raw: Any, n: int, name: str) -> list[list[float]]:
    """n vectors of one length, every value a finite number: anything else is the provider's mistake."""
    import math
    ok = isinstance(raw, list) and len(raw) == n and all(isinstance(v, list) and v for v in raw)
    if ok:
        size = len(raw[0])
        ok = all(len(v) == size and all(isinstance(x, int | float) and math.isfinite(x) for x in v) for v in raw)
    if not ok:
        raise ProviderError(f"{name}: unexpected embeddings")
    return [[float(x) for x in v] for v in raw]


def _embed(http: httpx.Client, name: str, url: str, headers: dict[str, str], model: str,
           payload: dict[str, Any]) -> dict[str, Any]:
    """OpenAI-style /embeddings (Ollama, and any OpenAI-compatible server). Returns {"model", "vectors"}."""
    texts = _embed_inputs(model, payload)
    try:
        r = http.post(f"{url}/embeddings", json={"model": model, "input": texts}, headers=headers, **_limit(payload))
    except httpx.HTTPError as exc:
        raise ProviderError(f"{name}: {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise _error(name, r)
    try:
        data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        raw = [d["embedding"] for d in data]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ProviderError(f"{name}: unexpected response") from exc
    return {"model": model, "vectors": _vectors(raw, len(texts), name)}


def _embed_cloudflare(http: httpx.Client, base: str, key: str, model: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Workers AI text embeddings on its own /ai/run: {"text": [...]} -> {"result": {"shape", "data"}}."""
    texts = _embed_inputs(model, payload)
    try:
        r = http.post(f"{base.removesuffix('/v1')}/run/{model}", json={"text": texts},
                      headers={"Authorization": f"Bearer {key}"}, **_limit(payload))
    except httpx.HTTPError as exc:
        raise ProviderError(f"cloudflare: {type(exc).__name__}") from exc
    observe("cloudflare-embed", r)
    if r.status_code != 200:
        raise _error("cloudflare", r)
    try:
        raw = r.json()["result"]["data"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderError("cloudflare: unexpected response") from exc
    return {"model": model, "vectors": _vectors(raw, len(texts), "cloudflare")}


def model_id(route: Route, env: dict[str, str]) -> str:
    override = env.get("MODEL_" + route.name.upper().replace("-", "_"))
    return override or DEFAULT_MODEL_IDS.get(route.name, route.model)


REASONING_ROOM = 1024


def _limit(payload: dict[str, Any]) -> dict[str, float]:
    """The shorter time limit the router sets while a person is waiting; otherwise the client's own."""
    return {"timeout": float(payload["timeout"])} if payload.get("timeout") else {}


def openai_compatible(provider: Provider, *, client: httpx.Client | None = None,
                      env: dict[str, str] | None = None, timeout: float = 60.0
                      ) -> Callable[[Route, Any], str]:
    """Return an adapter(route, payload) -> text. payload: {"messages": [...], "max_tokens"?: int}, or
    {"embed": [texts], "task"?: "query" | "document"} -> {"model": str, "vectors": [[float]]}."""
    env = dict(os.environ) if env is None else env
    http = client or httpx.Client(timeout=timeout)

    def call(route: Route, payload: dict[str, Any]) -> Any:
        if route.paid or route.provider in PAID_PROVIDERS:
            raise ProviderError("paid routes are never called")     # second line of defence
        key = env.get(provider.key_env)
        if not key:
            raise ProviderError(f"{provider.key_env} not set")
        if "{account}" in provider.base_url and not env.get("CLOUDFLARE_ACCOUNT_ID"):
            raise ProviderError("CLOUDFLARE_ACCOUNT_ID not set")
        if "{freellmapi}" in provider.base_url:
            if not env.get("FREELLMAPI_URL"):
                raise ProviderError("FREELLMAPI_URL not set")
            if not is_private_url(env["FREELLMAPI_URL"]):
                raise ProviderError("freellmapi: the pool must be self-hosted on a private address")
        base = provider.base_url.format(account=env.get("CLOUDFLARE_ACCOUNT_ID", ""),
                                        freellmapi=env.get("FREELLMAPI_URL", "").rstrip("/"))
        if "audio" in payload:
            return _transcribe(http, provider, base, key, model_id(route, env), payload)
        if "embed" in payload:
            if provider.name == "cloudflare":
                return _embed_cloudflare(http, base, key, embed_model(route, env), payload)
            return _embed(http, provider.name, base, {"Authorization": f"Bearer {key}"}, embed_model(route, env),
                          payload)
        body = {"model": model_id(route, env), "messages": payload["messages"]}
        if "max_tokens" in payload:
            body["max_tokens"] = payload["max_tokens"]
        if provider.name == "groq" and "gpt-oss" in body["model"]:
            # A reasoning model: its thinking counts against max_tokens and cut answers off mid-sentence in the
            # 5 Dec trial. Keep the thinking short and give it its own room on top of the answer's.
            body["reasoning_effort"] = "low"
            if "max_tokens" in body:
                body["max_tokens"] += REASONING_ROOM
        try:
            r = http.post(f"{base}/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"},
                          **_limit(payload))
        except httpx.HTTPError as exc:
            raise ProviderError(f"{provider.name}: {type(exc).__name__}") from exc
        observe(provider.name, r)
        if r.status_code != 200:
            # 429 = quota or rate limit: the router rests the route for Retry-After and falls back.
            raise _error(provider.name, r)
        if provider.name == "freellmapi":
            _check_upstream(r, env)
        try:
            return r.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, ValueError) as exc:
            raise ProviderError(f"{provider.name}: unexpected response") from exc

    return call


def pool_allowlist(env: dict[str, str]) -> set[str]:
    return {p.strip().lower() for p in env.get("FREELLMAPI_PROVIDERS", "").split(",") if p.strip()}


# Providers the router itself only ever gives public data: the pool must not become a way round that.
PUBLIC_ONLY_UPSTREAMS = ("gemini", "google", "openrouter", "cerebras", "mistral")


def pool_public_only(env: dict[str, str]) -> set[str]:
    return {p for p in pool_allowlist(env) if any(name in p for name in PUBLIC_ONLY_UPSTREAMS)}


def _check_upstream(response: httpx.Response, env: dict[str, str]) -> None:
    """ADR-0006: when a provider list is set, an answer from outside it is thrown away and reported.
    This is a tripwire (the text has already been sent); the guarantee is which keys the pool holds."""
    allowed = pool_allowlist(env)
    if not allowed:
        return
    via = response.headers.get("x-routed-via", "")
    if via.split("/")[0].strip().lower() in allowed:
        return
    OBSERVED_LIMITS.setdefault("freellmapi", {})["violation"] = via[:80] or "an unnamed provider"
    raise ProviderError("freellmapi: answered by a provider outside FREELLMAPI_PROVIDERS", retry_after=86400.0)


def _transcribe(http: httpx.Client, provider: Provider, base: str, key: str, model: str,
                payload: dict[str, Any]) -> str:
    """OpenAI-style speech to text (Groq Whisper). payload: {"audio": bytes, "filename"?, "language"?}."""
    if provider.name == "cloudflare":
        return _transcribe_cloudflare(http, base, key, model, payload)
    data = {"model": model, "response_format": "json", "temperature": "0"}
    if payload.get("language"):
        data["language"] = payload["language"]
    name = payload.get("filename", "voice.ogg")
    kind = {"webm": "audio/webm", "mp4": "audio/mp4"}.get(name.rsplit(".", 1)[-1], "audio/ogg")
    files = {"file": (name, payload["audio"], kind)}
    try:
        r = http.post(f"{base}/audio/transcriptions", data=data, files=files,
                      headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        raise ProviderError(f"{provider.name}: {type(exc).__name__}") from exc
    observe(provider.name + "-audio", r)           # audio has its own limits: never mix them with chat
    if r.status_code != 200:
        raise _error(provider.name, r)
    try:
        return str(r.json().get("text", "")).strip()
    except ValueError as exc:
        raise ProviderError(f"{provider.name}: unexpected response") from exc


def _transcribe_cloudflare(http: httpx.Client, base: str, key: str, model: str, payload: dict[str, Any]) -> str:
    """Cloudflare has no OpenAI-style audio endpoint: its own /ai/run takes base64 audio (docs, 23 Dec 2026)."""
    body: dict[str, Any] = {"audio": base64.b64encode(payload["audio"]).decode("ascii"), "task": "transcribe"}
    if payload.get("language"):
        body["language"] = payload["language"]
    try:
        r = http.post(f"{base.removesuffix('/v1')}/run/{model}", json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        raise ProviderError(f"cloudflare: {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise _error("cloudflare", r)
    try:
        return str(r.json()["result"]["text"]).strip()
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderError("cloudflare: unexpected response") from exc


def build_adapters(*, client: httpx.Client | None = None,
                   env: dict[str, str] | None = None) -> dict[str, Callable[[Route, Any], str]]:
    shared = client or httpx.Client(timeout=60.0)            # one connection pool for all providers
    adapters = {name: openai_compatible(p, client=shared, env=env) for name, p in PROVIDERS.items()}
    for provider in LOCAL_URLS:                               # Anantam's own machines (children's data allowed)
        adapters[provider] = local_ollama(provider, client=client, env=env)
    for provider in LOCAL_SPEECH:                             # A.R.T.H.U.R.'s voice on the founder's PC
        adapters[provider] = local_speech(provider, client=client, env=env)
    adapters["whisper_local"] = local_whisper(client=client, env=env)   # and A.R.T.H.U.R.'s ears
    if (env if env is not None else os.environ).get("CLAUDE_LANE_DIRECT") == "1":
        # Direct calls to the founder's Claude plan (Agent SDK, capped). Off by default: the claude-lane route
        # outranks the free models, so without this switch Claude work goes through the queued lane only.
        from app.router.claude_lane_sdk import claude_lane_adapter, shared_budget
        adapters["claude_lane"] = claude_lane_adapter(shared_budget(env))   # one daily cap with the lane jobs
    return adapters


def extra_routes(*, pool_internal: bool = False) -> list[Route]:
    """Routes beyond the launch registry. Public data only (ADR-0002); the self-hosted pool may also get
    internal data when the founder switches it on (ADR-0006). Never confidential or children's data."""
    from app.core.facts import Sensitivity
    P = {Sensitivity.PUBLIC}
    pool = P | ({Sensitivity.INTERNAL} if pool_internal else set())
    light = {"classify", "extract", "summarise", "draft", "converse"}
    return [
        Route("cerebras-large", "cerebras", "gpt-oss-120b", "gpt-oss", light | {"reason"}, P,
              daily_requests=None, quality={"reason": 0.7, "draft": 0.7}),
        Route("mistral-small", "mistral", "mistral-small", "mistral", light, P,
              daily_requests=None, quality={"draft": 0.65}),
        Route("freellmapi-pool", "freellmapi", "auto (pooled free tiers)", "pool-mixed", light, pool,
              daily_requests=None, quality={"classify": 0.6, "draft": 0.45, "converse": 0.35}),
    ]


# Anantam's own machines: Ollama on the server (core_cpu) and on the founder's PC over Tailscale (worker).
# These are the only routes allowed to see children's data, so their address must be private.
LOCAL_URLS = {"core_cpu": "CORE_CPU_URL", "worker": "WORKER_URL"}
LOCAL_DEFAULT_MODELS = {"core-cpu": "qwen2.5:3b", "pc-worker": "qwen2.5:7b", "pc-vision": "qwen3-vl:4b"}


def is_private_url(url: str) -> bool:
    """Loopback, private networks, or Tailscale (100.64.0.0/10, *.ts.net). Never the public internet."""
    import ipaddress
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")


def local_ollama(provider: str, *, client: httpx.Client | None = None,
                 env: dict[str, str] | None = None) -> Callable[[Route, Any], Any]:
    """Ollama's OpenAI-compatible endpoint on Anantam's own machines. No key; private addresses only.
    Chat as text, or {"embed": [...]} as {"model", "vectors"} (Ollama's /v1/embeddings)."""
    env = dict(os.environ) if env is None else env
    http = client or httpx.Client(timeout=180.0)          # CPU models are slow; be patient

    def call(route: Route, payload: dict[str, Any]) -> Any:
        url = (env.get(LOCAL_URLS[provider]) or "").rstrip("/")
        if not url:
            raise ProviderError(f"{LOCAL_URLS[provider]} not set")
        if not is_private_url(url):
            raise ProviderError(f"{provider}: refusing a public address for local data")
        if "audio" in payload:
            raise ProviderError(f"{provider}: no local transcription model")
        if "embed" in payload:
            return _embed(http, provider, url, {}, embed_model(route, env), payload)
        model = env.get("MODEL_" + route.name.upper().replace("-", "_")) or LOCAL_DEFAULT_MODELS.get(
            route.name, "qwen2.5:3b")
        body = {"model": model, "messages": payload["messages"], "stream": False}
        if "max_tokens" in payload:
            body["max_tokens"] = payload["max_tokens"]
        try:
            r = http.post(f"{url}/chat/completions", json=body, **_limit(payload))
        except httpx.HTTPError as exc:
            raise ProviderError(f"{provider}: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise _error(provider, r)
        try:
            return r.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, ValueError) as exc:
            raise ProviderError(f"{provider}: unexpected response") from exc

    return call


# Local text-to-speech servers with the OpenAI /v1/audio/speech shape (docs/research/2026-12-05-local-voices.md):
# Chatterbox via chatterbox-tts-api (port 4123), Kokoro-82M via Kokoro-FastAPI (port 8880).
LOCAL_SPEECH = {"chatterbox": "CHATTERBOX_URL", "kokoro": "KOKORO_URL"}
SPEECH_VOICES = {"chatterbox": "", "kokoro": "bm_george"}


def local_speech(provider: str, *, client: httpx.Client | None = None,
                 env: dict[str, str] | None = None) -> Callable[[Route, Any], bytes]:
    """Spoken audio from a voice server on Anantam's own machine. Private addresses only; returns WAV/MP3 bytes."""
    env = dict(os.environ) if env is None else env
    http = client or httpx.Client(timeout=60.0)

    def call(route: Route, payload: dict[str, Any]) -> bytes:
        url = (env.get(LOCAL_SPEECH[provider]) or "").rstrip("/")
        if not url:
            raise ProviderError(f"{LOCAL_SPEECH[provider]} not set")
        if not is_private_url(url):
            raise ProviderError(f"{provider}: refusing a public address")
        text = str(payload.get("speak") or "")[:1200]
        body: dict[str, Any] = {"model": "kokoro" if provider == "kokoro" else "chatterbox", "input": text,
                                "response_format": "mp3" if provider == "kokoro" else "wav"}
        voice = payload.get("voice") or env.get(provider.upper() + "_VOICE") or SPEECH_VOICES[provider]
        if voice:
            body["voice"] = voice
        if provider == "chatterbox":
            body["exaggeration"] = float(payload.get("exaggeration", 0.5))
            body["cfg_weight"] = float(payload.get("cfg_weight", 0.5))
        else:
            body["speed"] = float(payload.get("speed", 1.0))
        try:
            r = http.post(f"{url}/v1/audio/speech", json=body)
        except httpx.HTTPError as exc:
            raise ProviderError(f"{provider}: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise _error(provider, r)
        if not r.content:
            raise ProviderError(f"{provider}: empty audio")
        return r.content

    return call


# Local speech to text: faster-whisper behind an OpenAI-shaped server (speaches, port 8001) on the founder's PC.
# Private addresses only. "transcribe" returns text like every other route; "transcribe_scored" returns the text
# with Whisper's own confidence, which the wake word check needs (app/voice/stt.py).
LOCAL_WHISPER_ENV = "WHISPER_URL"
WHISPER_DEFAULT_MODEL = "Systran/faster-whisper-small.en"


def whisper_port_clash(env: dict[str, str]) -> bool:
    """WHISPER_URL points at Arthur's own server (both used port 8000 before 23 Dec 2026), so Whisper can't answer."""
    from urllib.parse import urlparse
    u = urlparse(env.get(LOCAL_WHISPER_ENV) or "")
    own = str(env.get("AOS_PORT") or "8000")
    return u.hostname in ("127.0.0.1", "localhost", "::1") and str(u.port or 80) == own


def local_whisper(*, client: httpx.Client | None = None,
                  env: dict[str, str] | None = None) -> Callable[[Route, Any], Any]:
    env = dict(os.environ) if env is None else env
    http = client or httpx.Client(timeout=30.0)

    def call(route: Route, payload: dict[str, Any]) -> Any:
        url = (env.get(LOCAL_WHISPER_ENV) or "").rstrip("/")
        if not url:
            raise ProviderError(f"{LOCAL_WHISPER_ENV} not set")
        if not is_private_url(url):
            raise ProviderError("whisper-local: refusing a public address")
        if "audio" not in payload:
            raise ProviderError("whisper-local: transcription only")
        data = {"model": env.get("WHISPER_MODEL") or WHISPER_DEFAULT_MODEL, "response_format": "verbose_json",
                "temperature": "0"}
        if payload.get("language"):
            data["language"] = payload["language"]
        if payload.get("prompt"):
            data["prompt"] = str(payload["prompt"])[:200]     # e.g. "Arthur": biases Whisper toward the name
        name = payload.get("filename", "voice.wav")
        kind = {"webm": "audio/webm", "mp4": "audio/mp4", "ogg": "audio/ogg"}.get(name.rsplit(".", 1)[-1],
                                                                                   "audio/wav")
        try:
            r = http.post(f"{url}/v1/audio/transcriptions", data=data, files={"file": (name, payload["audio"], kind)})
        except httpx.HTTPError as exc:
            raise ProviderError(f"whisper-local: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise _error("whisper-local", r)
        try:
            body = r.json()
        except ValueError as exc:
            raise ProviderError("whisper-local: unexpected response") from exc
        if payload.get("scored"):
            from app.voice.stt import transcript_from_verbose
            return transcript_from_verbose(body, engine="whisper-local")
        return str(body.get("text", "")).strip()

    return call


def with_availability(routes: list[Route], env: dict[str, str]) -> list[Route]:
    """Switch off cloud routes whose key (or URL) isn't on the server yet, so the router skips them."""
    for r in routes:
        if r.provider == "whisper_local":
            url = env.get(LOCAL_WHISPER_ENV) or ""
            r.available = bool(url) and is_private_url(url) and not whisper_port_clash(env)
            continue
        if r.provider in LOCAL_SPEECH:
            url = env.get(LOCAL_SPEECH[r.provider]) or ""
            r.available = bool(url) and is_private_url(url)
            continue
        if r.provider in LOCAL_URLS:
            url = env.get(LOCAL_URLS[r.provider]) or ""
            r.available = bool(url) and is_private_url(url) and (r.available or r.provider == "worker")
            continue
        p = PROVIDERS.get(r.provider)
        if p is None:
            continue                      # Claude-lane routes manage their own availability
        ok = bool(env.get(p.key_env))
        if "{account}" in p.base_url:
            ok = ok and bool(env.get("CLOUDFLARE_ACCOUNT_ID"))
        if "{freellmapi}" in p.base_url:
            ok = ok and bool(env.get("FREELLMAPI_URL"))
        r.available = r.available and ok
    return routes


def build_router(settings, *, env: dict[str, str] | None = None, client: httpx.Client | None = None,
                 worker_online: bool = False, claude_lane_active: bool = True):
    """The production router: launch registry + extra free routes, keyed from the server's env."""
    from app.router.policy import Router, default_routes
    env = dict(os.environ) if env is None else env
    routes = default_routes(allow_confidential_groq=settings.allow_confidential_on_groq,
                            allow_confidential_cloudflare=settings.allow_confidential_on_cloudflare,
                            worker_online=worker_online, claude_lane_active=claude_lane_active)
    # Internal data to the pool needs the founder's switch AND a named provider list to check answers against.
    blocked = pool_public_only(env) if settings.allow_internal_on_pool else set()
    if blocked:
        OBSERVED_LIMITS.setdefault("freellmapi", {})["blocked"] = ", ".join(sorted(blocked))
    else:
        OBSERVED_LIMITS.get("freellmapi", {}).pop("blocked", None)
    pool_internal = settings.allow_internal_on_pool and bool(pool_allowlist(env)) and not blocked
    routes = with_availability(routes + extra_routes(pool_internal=pool_internal), env)
    router = Router(routes, build_adapters(client=client, env=env))
    # Which model each embedding route uses: the memory index (app/pa/semantic.py) keeps vectors of one model apart
    # from another's and re-indexes when one changes.
    router.embed_models = {r.name: embed_model(r, env) for r in routes if "embed" in r.capabilities}
    # Addresses on Anantam's own machine, for asking whether those programs are running (app/router/probe.py).
    router.local_env = {k: env[k] for k in (*LOCAL_SPEECH.values(), LOCAL_WHISPER_ENV, "AOS_PORT") if env.get(k)}
    return router
