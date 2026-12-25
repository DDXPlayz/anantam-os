"""Changing a draft the way a person asked, by rules: "make it shorter", "no hashtags", "change X to Y".

Exact changes are the same whoever makes them, so they are always made here, at once. Changes of style are made here
only when no AI can. Whatever isn't understood is handed back in `left`, never quietly dropped.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.pa import hinglish

HASHTAG = re.compile(r"#\w+")
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]+")
SENTENCE = re.compile(r"(?<=[.!?…])[\"”']?\s+(?=[\"“'A-Z0-9{#])")
QUOTED = r"[\"“”'‘’](?P<{0}>.+?)[\"“”'‘’](?!\w)"
FORMAL = {"let's": "let us", "don't": "do not", "can't": "cannot", "won't": "will not", "isn't": "is not",
          "aren't": "are not", "didn't": "did not", "doesn't": "does not", "we're": "we are", "you're": "you are",
          "it's": "it is", "we'd": "we would", "we'll": "we will", "you'll": "you will", "that's": "that is",
          "i'm": "I am", "we've": "we have", "kids": "students", "awesome": "excellent", "super": "very",
          "a lot of": "many", "hi": "Dear", "hey": "Dear"}
CASUAL = {v: k for k, v in FORMAL.items() if "'" in k and k != "i'm"}
SIMPLE = {"utilise": "use", "utilize": "use", "facilitate": "help", "demonstrate": "show", "participate": "take part",
          "approximately": "about", "commence": "start", "additionally": "also", "therefore": "so",
          "organisation": "group", "in order to": "to", "assistance": "help", "purchase": "buy", "numerous": "many"}
FILLER = re.compile(r"(?:please|pls|thanks?(?: you)?|ok(?:ay)?|yes|no|but|and|also|just|it'?s (?:good|fine|nice|ok)|"
                    r"(?:looks |all |very )?(?:good|nice|fine)|the rest is (?:good|fine)|otherwise (?:good|fine))+")
_IT = (r"(?:it|this|that|(?:the |this |that |my )?(?:whole )?(?:post|draft|caption|text|email|mail|message|one|"
       r"wording|version|tone))")
_LEAD = (r"(?:(?:can|could|would) you |please |pls |just |also |maybe |and |i want |i'd like |make |keep |"
         rf"should be |needs to be |a (?:bit|little|lot|touch) |much |way |too |slightly |sound |to be |{_IT} )*")
SHORTER = re.compile(rf"{_LEAD}(?:shorter|shorten(?: {_IT})?|short(?: and \w+)?|brief(?:er)?|concise|crisp(?:er)?|"
                     rf"tighter|tighten(?: {_IT})?(?: up)?|punch(?:y|ier)|snapp(?:y|ier)|too long|less wordy|"
                     rf"(?:cut|trim) {_IT}(?: down)?)(?: please)?")
VERY_SHORT = re.compile(r"\b(?:much|way|very|super|really) short|\bone line|\bone sentence|\bas short as", re.I)
SIZE = re.compile(r"\b(?:under|below|max(?:imum)?|within|in|to|about|around|at most|less than|only)?\s*(\d{1,3}) "
                  r"words?\b", re.I)
LONGER = re.compile(rf"{_LEAD}(?:longer|lengthen(?: {_IT})?|more detail(?:ed|s)?|too short|expand(?: {_IT})?)"
                    r"(?: please)?")
FORMAL_ASK = re.compile(rf"{_LEAD}(?:more )?(?:formal|professional|serious|less casual)(?: tone)?(?: please)?")
CASUAL_ASK = re.compile(rf"{_LEAD}(?:more )?(?:casual|friendl(?:y|ier)|relaxed|informal|less formal|"
                        r"conversational)(?: tone)?(?: please)?")
SIMPLE_ASK = re.compile(rf"{_LEAD}(?:more )?(?:simpler|simple|simplify(?: {_IT})?|easier(?: to read)?|"
                        r"simple(?:r)? (?:words|language|english))(?: please)?")
AGAIN = re.compile(rf"{_LEAD}(?:(?:rewrite|redo|rephrase|reword|rework|write)(?: {_IT})?(?: again)?|try again|"
                   r"(?:something |completely |totally )*(?:different|new)(?: (?:one|version|post|words|wording))?|"
                   r"(?:give me )?an?(?:other|n alternative)(?: (?:one|version|option|try))?|better|"
                   rf"(?:i )?(?:don'?t|do not) like {_IT}|less (?:boring|generic|robotic)|(?:boring|generic|bad))"
                   r"(?: please)?")
_DROP = r"(?:remove|drop|delete|no|without|take out|cut|lose|get rid of|skip|strip|don'?t (?:use|want|need))"
_ART = r"(?:the |all |any |all the |those |these |its |so many )*"


@dataclass
class Edit:
    text: str
    did: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)      # parts of the note no rule could carry out
    exact: bool = True                                 # nothing but changes that have one right result
    again: bool = False                                # they want a fresh version: the caller writes one


def split_tags(text: str) -> tuple[str, list[str]]:
    """The words, and the hashtags on the last lines."""
    lines, tags = text.rstrip().split("\n"), []
    while lines and (not lines[-1].strip() or not HASHTAG.sub("", lines[-1]).strip()):
        tags = HASHTAG.findall(lines.pop()) + tags
    if lines and not tags:                              # hashtags straight after the last sentence
        m = re.search(r"((?:\s*#\w+)+)\s*$", lines[-1])
        if m:
            tags, lines[-1] = HASHTAG.findall(m.group(1)), lines[-1][:m.start()].rstrip()
    return "\n".join(lines).rstrip(), tags


def _paras(body: str) -> list[list[str]]:
    return [[s.strip() for s in SENTENCE.split(" ".join(p.split())) if s.strip()]
            if "\n" not in p.strip() else [ln.strip() for ln in p.split("\n") if ln.strip()]
            for p in re.split(r"\n\s*\n", body) if p.strip()]


def _text(paras: list[list[str]], tags: list[str]) -> str:
    body = "\n\n".join(" ".join(p) for p in paras if p)
    return tidy(body + ("\n\n" + " ".join(tags) if tags else ""))


def tidy(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([,.!?;:])(?=\s|$)", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()
    return re.sub(r"(^|[.!?]\s+|\n)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)


def shorten(text: str, words: int | None = None, *, hard: bool = False, email: bool = False) -> str | None:
    """Fewer sentences, none of them changed. The opening always stays; so do numbers and questions if they fit.

    None when there is nothing that can go."""
    body, tags = split_tags(text)
    paras = _paras(body)
    flat = [(i, j, s) for i, p in enumerate(paras) for j, s in enumerate(p)]
    if not flat:
        return None
    size = {(i, j): len(s.split()) for i, j, s in flat}

    def fixed(i: int, j: int, s: str) -> bool:
        if email:
            return s.endswith(",") or i in (0, len(paras) - 1) or "{" in s
        return (i, j) == flat[0][:2]
    keep = {(i, j) for i, j, s in flat if fixed(i, j, s)}
    room = words or (0 if hard else int(sum(size.values()) * 0.6))
    loose = [(i, j, s) for i, j, s in flat if (i, j) not in keep]
    loose.sort(key=lambda x: (not re.search(r"\d", x[2]), not (email and "?" in x[2]), x[0], x[1]))
    must = [x for x in loose if email and "?" in x[2]][:1]           # an email without its question is no use
    keep |= {(i, j) for i, j, _ in must}
    for i, j, _ in loose:
        if (i, j) not in keep and sum(size[k] for k in keep) + size[(i, j)] <= room:
            keep.add((i, j))
    if len(keep) == len(flat):
        if len(tags) > 1 and words is None:
            return _text(paras, tags[:1])
        return None
    out = [[s for j, s in enumerate(p) if (i, j) in keep] for i, p in enumerate(paras)]
    return _text(out, tags[:2] if hard else tags)


def _swap(text: str, table: dict[str, str]) -> str:
    for a, b in table.items():
        text = re.sub(rf"(?<![\w']){re.escape(a)}(?![\w'])",
                      lambda m, b=b: b[:1].upper() + b[1:] if m.group(0)[:1].isupper() else b, text, flags=re.I)
    return text


def _find(text: str, words: str) -> str | None:
    """Those words as they stand in the text, whatever the capitals."""
    words = words.strip(" .,")
    m = re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text, re.I) if words else None
    return m.group(0) if m else None


def _with_line(text: str, line: str, *, first: bool = False) -> str:
    line = line.strip()
    line = line[:1].upper() + line[1:] + ("" if line[-1:] in ".!?…" else ".")
    body, tags = split_tags(text)
    body = f"{line}\n\n{body}" if first else f"{body}\n\n{line}"
    return tidy(body + ("\n\n" + " ".join(tags) if tags else ""))


def _exact(text: str, note: str, did: list[str]) -> tuple[str, str]:
    """Changes that name their own words. Returns the new text and what is left of the note."""
    swap = re.compile(r"\b(?:replace|change|swap)\s+(?:the (?:word|words|line|phrase)\s+)?(?:" + QUOTED.format("qa")
                      + r"|(?P<a>.+?))\s+(?:with|to|by|for|into)\s+(?:" + QUOTED.format("qb")
                      + r"|(?P<b>[^;\n]+?))(?=$|[;\n]|\.\s|\.$|,? and (?:make|remove|add|drop|change)\b)", re.I)
    instead = re.compile(r"\b(?:say|write|use)\s+(?:" + QUOTED.format("qb") + r"|(?P<b>.+?))\s+instead of\s+(?:"
                         + QUOTED.format("qa") + r"|(?P<a>[^;,\n]+))", re.I)
    for pattern in (swap, instead):
        for m in list(pattern.finditer(note)):
            old, new = _find(text, m.group("qa") or m.group("a")), (m.group("qb") or m.group("b")).strip(" .")
            if old and new:
                text = tidy(re.sub(rf"(?<!\w){re.escape(old)}(?!\w)", lambda _, n=new: n, text))
                did.append(f'changed "{old}" to "{new}"')
                note = note.replace(m.group(0), " ", 1)
    add = re.compile(r"\b(?:add|put|include)\s+(?:(?:a |the )?(?:line|sentence|text|words?)\s*(?:saying|that says|:)?"
                     r"\s*)?(?P<where1>at the (?:start|end|top|beginning)\s*:?\s*)?" + QUOTED.format("q")
                     + r"(?P<where>\s+(?:at|in|to|as) the (?:start|end|top|beginning|bottom|first line|last line))?|"
                     r"\b(?:add|put|include)\s+(?:a |another |one )?(?:line|sentence)\s+(?:saying|that says)\s+"
                     r"(?P<said>[^;\n]+)|"
                     r"\b(?P<edge>start|begin|open|end|finish|close)\s+(?:it )?with\s+(?:" + QUOTED.format("e")
                     + r"|:\s*(?P<e2>[^;\n]+))", re.I)
    for m in list(add.finditer(note)):
        line = m.group("q") or m.group("said") or m.group("e") or m.group("e2")
        where = (m.group("where") or "") + (m.group("where1") or "") + (m.group("edge") or "")
        text = _with_line(text, line, first=bool(re.search(r"start|top|begin|open|first", where, re.I)))
        did.append(f'added "{line.strip()}"')
        note = note.replace(m.group(0), " ", 1)
    drop = re.compile(rf"\b{_DROP}\s+(?:the (?:words?|line|sentence|phrase|part)\s+)?" + QUOTED.format("q"), re.I)
    for m in list(drop.finditer(note)):
        old = _find(text, m.group("q"))
        if old:
            text = tidy(text.replace(old, ""))
            text = tidy(re.sub(r"(?m)^[ \t]*[.!?,;:]+[ \t]*", "", re.sub(r"([.!?])\s*[.!?,]+(?=\s|$)", r"\1", text)))
            did.append(f'took out "{old}"')
            note = note.replace(m.group(0), " ", 1)
    return text, note


def _tags_clause(text: str, clause: str, did: list[str]) -> str | None:
    body, tags = split_tags(text)
    if re.fullmatch(r"(?:please )?(?:use )?(?:fewer|less|too many|reduce(?: the)?) hashtags?", clause, re.I):
        if len(tags) < 2:
            return None
        did.append("fewer hashtags")
        return tidy(body + "\n\n" + " ".join(tags[:max(1, len(tags) // 2)]))
    m = re.fullmatch(r"(?:please )?(?:add|put|include|use) (?:the |a )?(?:hashtags? )?(#?\w+(?:[ ,]+#\w+)*)"
                     r"(?: (?:as (?:a )?)?hashtags?)?", clause, re.I)
    if m and ("#" in clause or "hashtag" in clause) and not re.match(
            r"(?:more|some|other|better|hashtags?)\b", m.group(1), re.I):
        new = ["#" + t.lstrip("#") for t in re.findall(r"#?\w+", m.group(1))]
        new = [t for t in new if t.lower() not in (x.lower() for x in tags)]
        did.append("added " + " ".join(new) if new else "those hashtags were already there")
        return tidy(body + "\n\n" + " ".join(tags + new))
    m = re.fullmatch(r"(?:please )?(?:only |just |keep |use |make it )*(\d|one|two|three) hashtags?(?: only)?", clause,
                     re.I)
    if m and tags:
        n = int({"one": 1, "two": 2, "three": 3}.get(m.group(1).lower(), m.group(1)))
        did.append(f"kept {min(n, len(tags))} hashtag(s)")
        return tidy(body + "\n\n" + " ".join(tags[:n]))
    if re.fullmatch(rf"(?:please )?(?:{_DROP} )+{_ART}(?:hash ?)?tags?", clause, re.I):
        did.append("took out the hashtags")
        return tidy(re.sub(r"[ \t]*#\w+", "", text))
    return None


def _parts_clause(text: str, clause: str, did: list[str]) -> str | None:
    if re.fullmatch(rf"(?:please )?(?:{_DROP} )+{_ART}emojis?", clause, re.I):
        did.append("took out the emojis" if EMOJI.search(text) else "there were no emojis in it")
        return tidy(EMOJI.sub("", text))
    if re.fullmatch(rf"(?:please )?(?:(?:{_DROP}|fewer|less) )+{_ART}exclamation(?: marks?| points?)?", clause, re.I):
        did.append("took out the exclamation marks")
        return re.sub(r"!+", ".", text)
    body, tags = split_tags(text)
    paras = _paras(body)
    if re.fullmatch(rf"(?:please )?{_DROP} {_ART}(?:numbers?|count|number of (?:students|kids|people))", clause, re.I):
        new = re.sub(r"\b\d[\d,]*\s+(?:more\s+)?(students?|kids|children|people)\b", r"our \1", body, flags=re.I)
        if new != body and not re.search(r"\d", new):
            did.append("took out the number")
            return tidy(new + ("\n\n" + " ".join(tags) if tags else ""))
        return None
    m = re.fullmatch(rf"(?:please )?{_DROP} {_ART}(first|opening|last|ending|closing|second)(?: (?:line|sentence|one|"
                     r"paragraph))?", clause, re.I)
    flat = [(i, j) for i, p in enumerate(paras) for j in range(len(p))]
    if m and len(flat) > 1:
        at = {"first": 0, "opening": 0, "second": 1}.get(m.group(1).lower(), -1)
        i, j = flat[at]
        if at == -1 and not re.search(r"sentence$", clause, re.I) and i > 0 and len(paras[i]) < 3:
            did.append(f'took out "{" ".join(paras.pop(i))}"')     # the last line as it is seen: its own paragraph
            return _text(paras, tags)
        did.append(f'took out "{paras[i].pop(j)}"')
        return _text(paras, tags)
    m = re.fullmatch(rf"(?:please )?(?:{_DROP} (?:the )?(?:part|line|sentence|bit|mention)s? (?:about|on|of|with)|"
                     r"(?:do not|don'?t) (?:mention|talk about)) (.+)", clause, re.I)
    if m:
        want = re.sub(r"^(?:the|our|a) ", "", m.group(1).strip().lower())
        stem = want.rstrip("s")
        cut = [s for p in paras for s in p if stem and stem in s.lower()]
        if cut and len(cut) < len(flat):
            did.append("took out " + ", ".join(f'"{s}"' for s in cut))
            return _text([[s for s in p if s not in cut] for p in paras], tags)
        return None
    m = re.fullmatch(rf"(?:please )?{_DROP} (?:the )?(?:words? )?(.+)", clause, re.I)
    if m:
        old = _find(body, m.group(1))
        if old and len(old) > 2:
            did.append(f'took out "{old}"')
            return tidy(re.sub(rf"(?<!\w){re.escape(old)}(?!\w)", "", text, count=1))
    return None


def _style(text: str, clause: str, did: list[str], more: Sequence[str], email: bool) -> str | None:
    size = SIZE.search(clause)
    if size or SHORTER.fullmatch(clause) or VERY_SHORT.search(clause):
        n = int(size.group(1)) if size else None
        new = shorten(text, n, hard=bool(VERY_SHORT.search(clause)), email=email)
        if new is None:
            return None
        did.append(f"shorter: {len(new.split())} words, was {len(text.split())}")
        return new
    if LONGER.fullmatch(clause):
        body, tags = split_tags(text)
        extra = next((x for x in more if x not in body), None)
        if extra is None:
            return None
        paras = _paras(body)
        paras.insert(max(1, len(paras) - 1), [extra])
        did.append("added a line")
        return _text(paras, tags)
    for ask, table, name in ((FORMAL_ASK, FORMAL, "more formal"), (CASUAL_ASK, CASUAL, "less formal"),
                             (SIMPLE_ASK, SIMPLE, "simpler words")):
        if ask.fullmatch(clause):
            new = _swap(text, table)
            if table is FORMAL:
                new = tidy(re.sub(r"!+", ".", EMOJI.sub("", new)))
            if new == text:
                return None
            did.append(name)
            return new
    return None


def edit(text: str, note: str, *, more: Sequence[str] = (), email: bool = False) -> Edit:
    out = Edit(text)
    note = hinglish.to_english(note) or note
    out.text, rest = _exact(text, " ".join(note.split()), out.did)
    for raw in re.split(r"[;,\n]|(?<=\w)[.!](?=\s|$)|\s+(?:and|but|then|also)\s+", rest):
        clause = raw.strip(" .!?:-").replace("’", "'")
        low = clause.lower()
        if not clause or FILLER.fullmatch(low):
            continue
        if low.startswith(("hashtags", "emojis")) and len(low.split()) == 1:
            clause = low = "remove " + low                   # "remove emojis and hashtags": the second half
        if AGAIN.fullmatch(low):
            out.again, out.exact = True, False
            continue
        new = _tags_clause(out.text, clause, out.did)
        if new is None:
            new = _parts_clause(out.text, clause, out.did)
        if new is None:
            out.exact = False
            new = _style(out.text, low, out.did, more, email)
        if new is None or not split_tags(new)[0].strip():
            out.left.append(clause)
        else:
            out.text = new
    return out


CAN_DO = ('"shorter", "under 40 words", "no hashtags", "remove the last line", "change X to Y", "add a line saying '
          '...", "more formal" or "rewrite it"')
