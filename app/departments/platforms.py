"""Facebook Page and YouTube Shorts publishing (founder's D6), via each platform's official, free API.

An approved Instagram post also goes to the Facebook Page (photos or video). An approved reel also goes to
YouTube as a Short. The same approval covers all of them, and each card says where it will go.

YouTube keeps uploads from unaudited API projects private (see docs/research/2026-12-02-reel-audio-youtube-facebook.md).
Until YOUTUBE_AUDITED=1, a Short is uploaded private and a one-tap "make it public" job goes to the social lead.
"""
from __future__ import annotations

import contextlib
import json
import os

import httpx

from app.departments.buffer import maybe_posted


class PlatformError(Exception):
    unsure = False                       # True: it may have been posted, so it must not be sent again
    token_rejected = False               # True: the platform refused our credentials; a person must renew them


class _Http:
    def __init__(self, client: httpx.Client | None) -> None:
        self._http = client

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=120)
        return self._http


class FacebookPage(_Http):
    name = "facebook"

    def __init__(self, page_id: str | None, token: str | None, *, client: httpx.Client | None = None,
                 version: str | None = None) -> None:
        super().__init__(client)
        self.page_id, self.token = page_id, token
        self.version = version or os.environ.get("IG_GRAPH_VERSION", "v23.0")

    @property
    def configured(self) -> bool:
        return bool(self.page_id and self.token)

    def _post(self, path: str, data: dict, *, posts: bool = False) -> dict:
        try:
            r = self.http.post(f"https://graph.facebook.com/{self.version}/{path}",
                               data={**data, "access_token": self.token})
        except httpx.HTTPError as exc:
            raise maybe_posted(PlatformError(f"facebook: {type(exc).__name__}"), posts, exc) from exc
        if r.status_code != 200:
            raise maybe_posted(PlatformError(f"facebook: HTTP {r.status_code}"), posts, r)     # never echo the token
        return r.json()

    def publish(self, urls: list[str], caption: str, video: bool = False) -> str:
        if not self.configured:
            raise PlatformError("facebook not configured")
        if video:
            return self._post(f"{self.page_id}/videos", {"file_url": urls[0], "description": caption}, posts=True)["id"]
        if len(urls) == 1:
            return self._post(f"{self.page_id}/photos", {"url": urls[0], "message": caption}, posts=True)["id"]
        ids = [self._post(f"{self.page_id}/photos", {"url": u, "published": "false"})["id"] for u in urls[:10]]
        data = {"message": caption}
        for i, fid in enumerate(ids):
            data[f"attached_media[{i}]"] = json.dumps({"media_fbid": fid})
        return self._post(f"{self.page_id}/feed", data, posts=True)["id"]


class YouTubeShorts(_Http):
    name = "youtube"

    def __init__(self, client_id: str | None, client_secret: str | None, refresh_token: str | None, *,
                 audited: bool = False, client: httpx.Client | None = None) -> None:
        super().__init__(client)
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.audited = audited

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.refresh_token)

    def check_token(self) -> None:
        """Raises PlatformError (token_rejected=True when Google refused the refresh token). Uses no upload quota."""
        self._token()

    def _token(self) -> str:
        try:
            r = self.http.post("https://oauth2.googleapis.com/token", data={
                "grant_type": "refresh_token", "client_id": self.client_id, "client_secret": self.client_secret,
                "refresh_token": self.refresh_token})
        except httpx.HTTPError as exc:
            raise PlatformError(f"youtube token: {type(exc).__name__}") from exc
        if r.status_code != 200:
            reason = ""
            with contextlib.suppress(ValueError, AttributeError):
                reason = str(r.json().get("error") or "")
            if r.status_code in (400, 401) and reason in ("invalid_grant", "unauthorized_client", "invalid_client", ""):
                err = PlatformError(
                    "youtube: Google rejected the YouTube refresh token"
                    + (f" ({reason})" if reason else f" (HTTP {r.status_code})")
                    + ". It has expired or been revoked: sign in again to make a new YOUTUBE_REFRESH_TOKEN "
                    "(a Google app still in Testing makes tokens that last only 7 days).")
                err.token_rejected = True
                raise err
            raise PlatformError(f"youtube token: HTTP {r.status_code}")
        return r.json()["access_token"]

    @staticmethod
    def metadata(caption: str, public: bool) -> dict:
        first = (caption.strip().splitlines() or ["Anantam"])[0]
        title = (first[:90].rstrip() + " #Shorts") if "#shorts" not in first.lower() else first[:100]
        return {"snippet": {"title": title, "description": caption[:4900], "categoryId": "27"},   # Education
                "status": {"privacyStatus": "public" if public else "private",
                           "selfDeclaredMadeForKids": False}}

    def upload(self, path: str, caption: str) -> str:
        if not self.configured:
            raise PlatformError("youtube not configured")
        token = self._token()
        meta, handed_over = self.metadata(caption, self.audited), False
        try:
            start = self.http.post(
                "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4"}, json=meta)
            if start.status_code != 200 or "location" not in start.headers:
                raise PlatformError(f"youtube upload start: HTTP {start.status_code}")
            handed_over = True
            with open(path, "rb") as fh:
                done = self.http.put(start.headers["location"], content=fh.read(),
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"})
        except httpx.HTTPError as exc:
            raise maybe_posted(PlatformError(f"youtube upload: {type(exc).__name__}"), handed_over, exc) from exc
        if done.status_code not in (200, 201):
            raise maybe_posted(PlatformError(f"youtube upload: HTTP {done.status_code}"), True, done)
        return done.json()["id"]
