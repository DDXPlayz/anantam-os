"""Weather, air, headlines, exchange rates and Wikipedia in chat (ADR-0024). LIVE_LOOKUPS=0 switches them off."""

from __future__ import annotations

from datetime import datetime

from app.core.floor import stepping_aside
from app.pa.lookups import IST, Lookups, understand
from app.pa.recall import search


def attach_lookups(org, env: dict[str, str]) -> None:
    org.lookups = Lookups(city=org.settings.city)
    on = (env.get("LIVE_LOOKUPS") or "1").strip() != "0"

    def handler(person: str, msg, text: str) -> str | None:
        if msg.button_reply or msg.has_media or not text:
            return None
        ask = understand(text, datetime.now(IST).date())
        if ask is None:
            return None
        if not on:
            return "Live lookups are switched off here (LIVE_LOOKUPS=0), so I can't check that."
        if ask.kind == "wiki":  # someone we know: our own records, and nothing leaves
            known = [f.line() for f in search(org, person, ask.what, 6) if ask.what in f.text.lower()]
            if known:
                return "From our own records:\n" + "\n".join(known)
        org.audit.record(person, "lookup", ask.kind, "asked", "")  # that it was asked, not what
        with stepping_aside():  # these services can be slow: everyone else goes on (ADR-0023)
            return org.lookups.answer(ask)

    org.dispatcher.handlers.append(handler)
