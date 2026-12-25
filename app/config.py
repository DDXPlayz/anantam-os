"""Settings. Brand values are placeholders until the team decides (domain, handles, PA name)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


# Who we are, in words every department uses (posts, pitches, applications, critiques). Neutral placeholders until
# the founder settles the new brand: change them in .env (ORG_ABOUT and friends), never in a prompt.
ABOUT = "a student-led nonprofit bringing hands-on STEM to students in NGO and government schools in Delhi NCR"
SHORT = "student-led STEM nonprofit"
HASHTAGS = "#STEMForAll #LearningByDoing #Anantam"


def _env(name: str, default: str) -> str:
    """An empty line in .env means "not set"."""
    return (os.environ.get(name) or "").strip() or default


@dataclass
class Settings:
    org_name: str = _env("ORG_NAME", "Anantam")
    about: str = _env("ORG_ABOUT", ABOUT).rstrip(".")     # completes the sentence "<name> is ..."
    short: str = _env("ORG_SHORT", SHORT)                 # the same in a few words: "a <short>"
    hashtags: str = _env("ORG_HASHTAGS", HASHTAGS)        # on posts written without a model
    pa_name: str = os.environ.get("PA_NAME", "A.R.T.H.U.R.")  # founder's choice, 2 Dec 2026; also the wake word
    domain: str | None = os.environ.get("ANANTAM_DOMAIN")  # undecided
    instagram_handle: str | None = os.environ.get("INSTAGRAM_HANDLE") or None  # undecided
    timezone: str = "Asia/Kolkata"
    city: str = _env("HOME_CITY", "New Delhi")            # "what's the weather" without a place means here
    # Q6, answered yes by the founder on 1 Dec 2026 (ADR-0002): confidential data (emails, meeting
    # audio; never children's data) may go to Groq and Cloudflare. Set the env var to 0 to withdraw.
    allow_confidential_on_groq: bool = os.environ.get("ALLOW_CONFIDENTIAL_GROQ", "1") == "1"
    allow_confidential_on_cloudflare: bool = os.environ.get("ALLOW_CONFIDENTIAL_CF", "1") == "1"
    # ADR-0006: internal data to the self-hosted FreeLLMAPI pool. Off until the founder says yes.
    allow_internal_on_pool: bool = os.environ.get("ALLOW_INTERNAL_POOL", "0") == "1"
    outreach_daily_cap: int = int(os.environ.get("OUTREACH_DAILY_CAP", "50"))
    posts_daily_cap: int = int(os.environ.get("POSTS_DAILY_CAP", "5"))
    kill_switches: set[str] = field(default_factory=set)

    @property
    def signoff(self) -> str:
        """How emails are signed."""
        return f"Team {self.org_name}"


settings = Settings()
