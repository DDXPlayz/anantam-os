"""Pages people photograph or scan (ADR-0024): read on this computer, shown, and kept only when asked.

Chat:
  a photo with "read this" (or "what does this say", "scan"); "read it" just after a photo; a PDF or a scan as a file
  the page                 the last one again
  notes from this page     its text (never the photo) goes through the meeting notes, as if typed
  keep this page as Rent letter; pages; page 2; find rent in my pages; forget page 2
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from app.channels.senders import SendError
from app.core.floor import stepping_aside
from app.media import pages
from app.media.pages import MARK, Page
from app.pa.speech_acts import Act, classify

IST = timezone(timedelta(hours=5, minutes=30))
RECENT = timedelta(hours=2)
SHOWN = 6000  # characters in one chat answer
_THING = (
    r"(?:it|this|that|them|these|(?:the|this|that|my|these|those|last)\s+(?:last\s+)?(?:pages?|photos?|pictures?|"
    r"pics?|images?|letters?|notices?|scans?|documents?|docs?|papers?|forms?|bills?|receipts?|posters?|notes?|"
    r"circulars?|pdfs?|files?|boards?|text))"
)
READ = re.compile(
    rf"(?:please |can you |could you )*(?:read|scan|ocr|transcribe|type out|copy out)(?: (?:out|me))?(?: {_THING})?"
    r"(?: (?:out|for me|to me|please|aloud))*|"
    rf"(?:please |can you |could you )*what(?:'s| is| does| do)? {_THING} (?:say|says|written|read)|"
    rf"what(?:'s| is) (?:written|the text)(?: (?:here|(?:on|in) {_THING}))?|"
    rf"(?:please )?(?:get|extract|pull|copy|give me) (?:me )?(?:the )?(?:text|words|writing)"
    rf"(?: (?:from|on|in|off|out of) "
    rf"{_THING})?|(?:isme|is(?: page| photo)? (?:me|mein|par|pe)) kya likha (?:hai|h)|(?:isko |ise |yeh |ye )?padh"
    r"(?:o|na|ke batao|do)?"
)
AGAIN = re.compile(r"(?:show(?: me)? |open )?(?:the|this|that|last|my last) page(?: again)?")
NOTES = re.compile(
    r"(?:make |take |write |pull |get )?(?:the )?(?:meeting )?notes (?:from|of|out of) (?:it|this|that|"
    r"(?:the|this|that|last) (?:page|photo|scan|pdf|document|letter))|"
    r"(?:use|treat|take) (?:it|this|that|(?:the|this|that) page) as (?:the )?(?:meeting )?notes"
)
KEEP = re.compile(
    r"(?:keep|save|store) (?:it|(?:this|that|the) (?:page|scan|letter|document|notice|pdf))"
    r"(?: as (?P<name>.{2,80}))?",
    re.I,
)
LIST = re.compile(r"(?:show |list |my |show my |saved )*(?:saved )?pages")
ONE = re.compile(r"(?:(?P<verb>show|open|forget|delete) )?(?:my )?page (?P<n>\d{1,3})")
FIND = re.compile(
    r"(?:find|search(?: for)?|look for) (?P<what>.{2,60}?) (?:in|on) (?:my |the |saved )*pages|"
    r"which page (?:says|mentions|has) (?P<what2>.{2,60})"
)


def attach_pages(org) -> None:
    d = org.dispatcher
    org.page_reader = pages.read  # replaced in tests
    last: dict[str, tuple[Page, str, datetime]] = {}  # person -> what was just read; never saved to disk
    photos: dict[str, tuple[str, str, datetime]] = {}  # person -> (channel, file id) of their newest photo
    kept: dict[str, dict] = {}
    if org.journal is not None:
        kept.update({p["id"]: p for p in org.journal.records("page")})

    def now() -> datetime:
        return datetime.now(timezone.utc)

    def mine(person: str) -> list[dict]:
        return sorted((p for p in kept.values() if p["by"] == person), key=lambda p: p["at"])

    def recent(person: str) -> tuple[Page, str] | None:
        got = last.get(person)
        return (got[0], got[1]) if got and now() - got[2] < RECENT else None

    def show(page: Page, name: str = "") -> str:
        count = f"{page.pages} page{'' if page.pages == 1 else 's'}"
        head = f"I've read {name or 'the page'}" + (f" ({count})" if page.of > 1 else "") + "."
        if page.pages < page.of:
            head += f" That is the first {page.pages} of {page.of}; send the rest as a separate file."
        if page.how == "vision":
            head += " Your local AI model read this one, so check names and numbers."
        elif page.sure < pages.SURE:
            head += (
                " I'm not sure of all of it: handwriting, Hindi and blurred photos read badly, so check it against "
                "the page."
            )
        text = page.text
        if len(text) > SHOWN:
            text = text[:SHOWN].rsplit("\n", 1)[0] + '\n... (cut here; "keep this page" saves all of it)'
        tail = "" if pages.about_children(page.text) else ' "Notes from this page" pulls out decisions and tasks.'
        return f'{head} Say "keep this page as ..." to save it.{tail}\n\n{MARK}\n{text}'

    def took(person: str, page: Page, name: str = "") -> str:
        """The answer for a page that was read. The audit says that it happened, never what the page says."""
        org.audit.record(person, "page.read", page.how, "failed" if page.problem else "ok", f"{page.pages} page(s)")
        if page.problem:
            return page.problem
        last[person] = (page, name, now())
        return show(page, name)

    org.page_taken = took

    def fetch(channel: str, fid: str) -> bytes | None:
        sender = org.senders.get(channel)
        try:
            return sender.download(fid) if sender is not None and hasattr(sender, "download") else None
        except SendError:
            return None

    def clean(text: str) -> str:
        return re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip(" .!?,")

    def read_file(person: str, channel: str, fid: str, name: str = "") -> str:
        with stepping_aside():  # reading takes seconds: everyone else goes on (ADR-0023)
            data = fetch(channel, fid)
            page = org.page_reader(data, name, org.router) if data is not None else None
        if page is None:
            return "I got it but couldn't fetch the file. Could you send it again in a minute?"
        return took(person, page, name)

    def not_a_session(k: str, fid: str) -> None:
        """A photo sent without words is taken for a session's photo. Once it turns out to be a page, take that back."""
        r = d.pending_intake.get(k)
        note = next((f for f in r.facts if f.kind == "founder_note"), None) if r is not None else None
        queued = [i for i in org.media_pending if i.get("id") == fid]
        if (
            note is None
            or str(note.value).strip()
            or r.activity.description != "Activity"
            or not any(i.get("activity") == f"activity:{r.activity.id}" for i in queued)
        ):
            return
        d.pending_intake.pop(k)
        d.last_question.pop(d.team.get(k, ""), None)
        d.activities[:] = [a for a in d.activities if a.id != r.activity.id]
        if org.journal is not None:
            org.journal.delete_record("activity", r.activity.id)
        org.media_pending[:] = [i for i in org.media_pending if i not in queued]

    def incoming(person: str, msg) -> str | None:
        """Before anything else looks at a file: is it a page to read?"""
        if not msg.has_media:
            return None
        kinds, asked = msg.media_kinds, bool(READ.fullmatch(clean(msg.text)))
        for i, kind in enumerate(kinds):
            name = msg.file_names[i] if i < len(msg.file_names) else ""
            page_file = (
                kind == "document"
                and pages.is_page_file(name)
                and (
                    asked or not msg.text or name.lower().endswith(".pdf") and classify(msg.text).act is not Act.REPORT
                )
            )
            if page_file or (kind == "image" and asked):
                return read_file(person, msg.channel, msg.media_ids[i], name)
        if "image" in kinds:
            photos[person] = (msg.channel, msg.media_ids[kinds.index("image")], now())
        return None

    d.preprocessors.insert(0, incoming)

    def words(person: str, msg, text: str) -> str | None:
        if msg.button_reply or msg.has_media or not text:
            return None
        low = clean(text)
        if READ.fullmatch(low):
            photo = photos.get(person)
            if photo is not None and now() - photo[2] < RECENT:
                photos.pop(person)
                not_a_session(d.key(msg), photo[1])
                return read_file(person, photo[0], photo[1])
            got = recent(person)
            if got:
                return show(*got)
            return (
                None
                if low in ("read", "read it", "read this", "read that")
                else ('Send me the photo or PDF with "read this", or use the page button beside the message box.')
            )
        if AGAIN.fullmatch(low):
            got = recent(person)
            return show(*got) if got else 'I haven\'t read a page in the last two hours. "pages" lists the saved ones.'
        if NOTES.fullmatch(low):
            got = recent(person)
            if not got:
                return 'Which page? Send it first, with "read this".'
            if pages.about_children(got[0].text):
                return (
                    "This page looks like a list of children or their families, so I won't pass it to the AI that "
                    "writes notes. It stays on this computer."
                )
            msg.text = "notes: " + got[0].text
            return next(
                (r for h in list(d.handlers) if h is not words and (r := h(person, msg, msg.text)) is not None), None
            )
        m = KEEP.fullmatch(re.sub(r"\s+", " ", text).strip(" .!"))
        if m:
            got = recent(person)
            if not got:
                return 'I have no page in hand. Send it first, with "read this".'
            title = (
                m.group("name") or got[1] or next((ln.strip() for ln in got[0].text.splitlines() if ln.strip()), "Page")
            )
            p = {
                "id": secrets.token_hex(5),
                "by": person,
                "at": now().isoformat(),
                "name": title[:80],
                "text": got[0].text[:200_000],
            }
            kept[p["id"]] = p
            if org.journal is not None:
                org.journal.put_record("page", p["id"], p)
            org.undo.did(person, "page", f"page saved: {p['name']}", id=p["id"])
            return (
                f"Saved as page {len(mine(person))}: {p['name']}. It stays on this computer, and only you can open it."
            )
        if LIST.fullmatch(low):
            return (
                "\n".join(
                    f"- page {n}: {p['name']} ({datetime.fromisoformat(p['at']).astimezone(IST):%d %b %Y})"
                    for n, p in enumerate(mine(person), 1)
                )
                or 'No saved pages. Send a photo with "read this", then "keep this page as ...".'
            )
        m = ONE.fullmatch(low)
        if m:
            all_, n = mine(person), int(m.group("n"))
            if not 1 <= n <= len(all_):
                return f'There\'s no page {n}. "pages" lists what is saved.'
            p = all_[n - 1]
            if m.group("verb") in ("forget", "delete"):
                kept.pop(p["id"])
                if org.journal is not None:
                    org.journal.delete_record("page", p["id"])
                org.undo.did(person, "", "saved page deleted",
                             how="it's gone for good, no copy is kept. Send the photo again to save it once more.")
                return f"Deleted: {p['name']}. The pages after it move up by one."
            last[person] = (Page(p["text"]), p["name"], now())
            return f"Page {n}, {p['name']}:\n\n{MARK}\n{p['text'][:SHOWN]}"
        m = FIND.fullmatch(low)
        if m:
            what = m.group("what") or m.group("what2")
            hits = [
                (n, p, ln.strip())
                for n, p in enumerate(mine(person), 1)
                for ln in [p["name"], *p["text"].splitlines()]
                if what in ln.lower()
            ]
            return (
                "\n".join(f"- page {n} ({p['name']}): {ln[:160]}" for n, p, ln in hits[:10])
                or f'None of your saved pages mentions "{what}".'
            )
        return None

    d.handlers.append(words)

    def unsave(person: str, data: dict) -> str:
        kept.pop(data["id"], None)
        if org.journal is not None:
            org.journal.delete_record("page", data["id"])
        return "The copy is deleted."

    org.undo.undoers["page"] = unsave
