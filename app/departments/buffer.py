"""Buffer (free plan: 1 API key) for LinkedIn and X posting. GraphQL at https://api.buffer.com.

Images are fetched by Buffer from public links, so we pass the same short-lived signed links as Instagram.
Docs checked 2 Dec 2026: developers.buffer.com (createPost, channels, rate limits 600 requests a day).
"""
from __future__ import annotations

import json

import httpx

ENDPOINT = "https://api.buffer.com"


class BufferError(Exception):
    pass


class BufferPublisher:
    def __init__(self, api_key: str | None, *, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self._http = client
        self._channels: dict[str, str] | None = None

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=30)
        return self._http

    def _query(self, query: str) -> dict:
        try:
            r = self.http.post(ENDPOINT, json={"query": query},
                               headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.HTTPError as exc:
            raise BufferError(f"buffer: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise BufferError(f"buffer: HTTP {r.status_code}")            # never echo the key
        body = r.json()
        if body.get("errors"):
            raise BufferError("buffer: " + str(body["errors"][0].get("message", "error"))[:200])
        return body.get("data") or {}

    def channels(self) -> dict[str, str]:
        """service name (linkedin, twitter, ...) -> channel id, cached."""
        if self._channels is None:
            orgs = self._query("query { account { organizations { id name } } }")["account"]["organizations"]
            found: dict[str, str] = {}
            for o in orgs:
                data = self._query("query { channels(input: { organizationId: " + json.dumps(o["id"])
                                   + " }) { id name service } }")
                for c in data.get("channels", []):
                    found.setdefault(str(c.get("service", "")).lower(), c["id"])
            self._channels = found
        return self._channels

    def publish(self, channel: str, text: str, image_urls: list[str] | None = None) -> str:
        if not self.configured:
            raise BufferError("buffer not configured")
        service = {"x": "twitter"}.get(channel, channel)
        cid = self.channels().get(service) or self.channels().get(channel)
        if not cid:
            raise BufferError(f"buffer: no {channel} channel connected")
        assets = ""
        if image_urls:
            assets = ", assets: [" + ", ".join("{ image: { url: " + json.dumps(u) + " } }"
                                                for u in image_urls[:4]) + "]"
        # JSON string literals are valid GraphQL string literals, so user text can't break the query.
        query = ("mutation { createPost(input: { text: " + json.dumps(text) + ", channelId: " + json.dumps(cid)
                 + ", schedulingType: automatic, mode: addToQueue" + assets + " }) { "
                 "... on PostActionSuccess { post { id } } ... on MutationError { message } } }")
        res = self._query(query).get("createPost") or {}
        if "post" in res and res["post"]:
            return str(res["post"]["id"])
        raise BufferError("buffer: " + str(res.get("message", "post not created"))[:200])
