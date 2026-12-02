"""Shared web reading for the scouts (leads and opportunities). Public pages only; no logins, no scraping
behind sign-in walls. The page text goes to a free model as public data and comes back as structured items."""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import httpx

from app.core.facts import Sensitivity
from app.router.policy import CallResult, Priority, Router

MAX_CHARS = 15000
USER_AGENT = "AnantamOS/0.1 (+nonprofit research bot; respects robots.txt)"


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href and href.startswith("http"):
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def page_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    text = re.sub(r"\s+", " ", " ".join(p.parts))
    return text[:MAX_CHARS]


def _internal_host(url: str) -> bool:
    """Links may not point the server at itself or a private network (literal IPs and local names)."""
    import ipaddress
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "") or host.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified


def fetch_text(url: str, client: httpx.Client | None = None) -> str:
    if not url.startswith("https://"):
        raise ValueError("only https pages are read")
    if _internal_host(url):
        raise ValueError("internal addresses are not read")
    http = client or httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    r = http.get(url)
    r.raise_for_status()
    return page_text(r.text)


def extract_items(router: Router | None, instruction: str, text: str) -> list[dict]:
    """Ask a free model for a JSON list. Anything unparsable is dropped, never guessed."""
    if router is None or not text:
        return []
    res = router.call("extract", Sensitivity.PUBLIC, {"messages": [
        {"role": "system", "content": instruction + "\nReply with a JSON array only. Use null when unknown. "
                                                    "Never invent values that are not on the page."},
        {"role": "user", "content": text}], "max_tokens": 1500}, priority=Priority.BATCH)
    if not isinstance(res, CallResult) or not isinstance(res.output, str):
        return []
    raw = res.output.strip()
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return []
    return [i for i in items if isinstance(i, dict)]
