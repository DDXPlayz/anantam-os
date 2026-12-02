"""The wake word: the PA's name, A.R.T.H.U.R. (founder decision, 2 Dec 2026).

In a direct chat the name is optional: "Arthur, remind me to call Ravi" and "remind me to call Ravi" do the
same thing. In a group chat the PA only answers messages that start with its name (or a button it sent), so
it never butts into the team's conversation.
"""
from __future__ import annotations

import re
from functools import lru_cache


# How voice notes and phone keyboards often mishear "Arthur". "author" is left out on purpose: too common.
ALIASES = ("hathor", "artur", "arther", "arthor", "aarthur", "आर्थर")


@lru_cache(maxsize=8)
def _pattern(pa_name: str, aliases: tuple[str, ...]) -> re.Pattern[str]:
    letters = [c for c in pa_name.lower() if c.isalpha()] or list("pa")
    name = r"\.?\s?".join(re.escape(c) for c in letters) + r"\.?"
    names = "|".join([name] + [re.escape(a) for a in aliases])
    return re.compile(rf"^\s*(?:(?:hey|hi|hello|ok|okay|oye|arre|yo)[\s,]+)?(?:{names})(?![a-z])[\s,:;!?.\-]*",
                      re.I)


def split_wake(text: str, pa_name: str, aliases: tuple[str, ...] = ALIASES) -> tuple[bool, str]:
    """(was the PA addressed by name, the message without the name)."""
    m = _pattern(pa_name, tuple(aliases)).match(text or "")
    if not m:
        return False, (text or "").strip()
    return True, text[m.end():].strip()


def spoken_name(pa_name: str) -> str:
    """'A.R.T.H.U.R.' -> 'Arthur', for friendly replies."""
    letters = "".join(c for c in pa_name if c.isalpha())
    return letters.capitalize() if letters else "PA"
