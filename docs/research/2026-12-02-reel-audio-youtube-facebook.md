# Reel audio, YouTube uploads, Facebook Pages (researched 2 Dec 2026)

## Instagram: trending audio on Reels, automatically (founder's D10)

Source: Meta's official docs, "Instagram Audio API"
(https://developers.facebook.com/documentation/instagram-platform/content-publishing/audio-api, updated 16 Jun
2026), and the Instagram Platform changelog (1 Jun 2026 entry).

- `GET /ig_audio?audio_type={music|original_sound}&user_id=...`: with no `search_query`, it returns
  **trending** audio. `search_query` filters by keyword.
- Publishing a Reel: `POST /{ig-user-id}/media` with `media_type=REELS`, `video_url`, and
  `audio_configuration={"audio_id": "...", "audio_volume": 1-100, "video_volume": 1-100}`. Then the usual
  `media_publish`.
- Only audio "authorized for third party use" is returned, so the selection may be smaller than in the app.
- No preview of a Reel with attached audio: it publishes as configured. That's why the approval card should
  name the track and link its preview (`on_platform_audio_preview_link`).
- **Requirements:**
  - "Instagram API with Facebook Login" (or Unified Login). It does NOT work with "Instagram API with
    Instagram Login".
  - A Business or Creator account connected to a Facebook Page.
  - The `instagram_basic` and `instagram_content_publish` permissions, and a User access token.
- Third-party scheduler blogs disagree about this capability. The vendor claims (Enji, Blotato) are less
  reliable than Meta's own page above.

Consequence: the Meta app must be set up with Facebook Login, against the Facebook Page connected to the
Instagram account. The same app and token can post to the Facebook Page.

## YouTube uploads

Source: YouTube Data API `videos.insert` documentation, and "Quota and Compliance Audits"
(https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits).

- Videos uploaded by **unverified API projects created after 28 Jul 2020 are locked private**, until the project
  passes a free compliance audit. You request it with the "YouTube API Services Audit and Quota Extension"
  form.
- Default quota is 10,000 units a day. An upload costs about 1,600, so roughly 6 uploads a day.
- Until the audit passes, Shorts upload as private and a person makes them public in YouTube Studio (one tap
  per video). Apply for the audit as soon as the project exists.

## Facebook Page posts

- Pages API: `POST /{page-id}/photos` (photo), `POST /{page-id}/feed` (text and link), `POST /{page-id}/videos`
  or Reels publishing. It needs a Page access token (`pages_manage_posts`, `pages_read_engagement`). Free.
