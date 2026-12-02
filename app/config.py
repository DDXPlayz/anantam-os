"""Settings. Brand values are placeholders until the team decides (domain, handles, PA name)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    org_name: str = "Anantam"
    pa_name: str = os.environ.get("PA_NAME", "A.R.T.H.U.R.")  # founder's choice, 2 Dec 2026; also the wake word
    domain: str | None = os.environ.get("ANANTAM_DOMAIN")  # undecided
    instagram_handle: str | None = os.environ.get("INSTAGRAM_HANDLE", "anantamracing")  # may change
    timezone: str = "Asia/Kolkata"
    # Q6, answered yes by the founder on 1 Dec 2026 (ADR-0002): confidential data (emails, meeting
    # audio; never children's data) may go to Groq and Cloudflare. Set the env var to 0 to withdraw.
    allow_confidential_on_groq: bool = os.environ.get("ALLOW_CONFIDENTIAL_GROQ", "1") == "1"
    allow_confidential_on_cloudflare: bool = os.environ.get("ALLOW_CONFIDENTIAL_CF", "1") == "1"
    # ADR-0006: internal data to the self-hosted FreeLLMAPI pool. Off until the founder says yes.
    allow_internal_on_pool: bool = os.environ.get("ALLOW_INTERNAL_POOL", "0") == "1"
    outreach_daily_cap: int = int(os.environ.get("OUTREACH_DAILY_CAP", "50"))
    posts_daily_cap: int = int(os.environ.get("POSTS_DAILY_CAP", "5"))
    kill_switches: set[str] = field(default_factory=set)


settings = Settings()
