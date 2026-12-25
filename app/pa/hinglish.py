"""Hinglish requests turned into the plain English ones the rules already know.

Hindi puts the verb last and marks who and what with small words after them: "Mrs Sharma ko workshop ke baare mein ek
mail likh do". So the verb is taken off the end, the small words say what each part is, and what comes out is "write
an email to Mrs Sharma about workshop". Everything after that (rights, approval, the work board) is the same code.

It answers None for anything it isn't sure of: reports, thinking aloud ("shayad", "soch raha hoon"), "let's" ("karte
hain") and "don't" ("mat karo") are never turned into a request.
"""
from __future__ import annotations

import re

HINDI = re.compile(
    r"\b(?:ke|ka|ki|ko|se|mein|kya|hai|hain|karo|kar|karna|kardo|krdo|kro|kijiye|banao|bana|banana|banado|banaiye|likho|"
    r"likh|likhna|likhdo|bhejo|bhej|bhejna|bhejdo|dhoondo|dhoondh|dhundo|dhundho|dhoond|dhund|khojo|chahiye|dikhao|"
    r"dikha|batao|bata|bolo|bol|kitne|kitni|kisne|kisi|kaun|badhao|badha|hatao|hata|chhota|chota|lamba|daalo|dalo|daal|"
    r"dal|daalna|dobara|phir|thoda|taiyaar|taiyar|tayyar|humne|hamare|hamari|apne|abhi|aaj|meri|mere|nikalo|lao)\b",
    re.I)
NOT_A_REQUEST = re.compile(
    r"\b(?:mat|nahi+|nahin|na karo|shayad|agar|soch (?:raha|rahi|rahe)|socho|karte hain|karenge|banate hain|banayenge|"
    r"kya pata(?! hai)|ho sakta|(?:kar|bana|likh|bhej|dhoo?ndh?|dhu?ndh?)n[ei] chahiye|chahiye (?:tha|the|thi)|"
    r"(?:bana|kar|bhej|likh) (?:diya|di|diye|liya)|ho (?:gaya|gayi|gaye)|hogaya)\b", re.I)

_END = (r"(?:\s*(?:do|de|dena|dijiye|dijiyega|dijie|dedo|na|hai|ke do|kar do|karke do|karo|kar|please|pls|yaar|bhai|ji|"
        r"jaldi|jaldi se|abhi|zara|lo|lena|le))*")
_KAR = r"(?:kar(?:o|na|do|dena|iye|wao|wa)?|kro|krdo|kr|kijiye|kijie)"
MAKE = (rf"(?:bana(?:o|na|do|iye|wao|wa|dena)?|likh(?:o|na|do|iye|wao|wa|dena)?|daa?l(?:o|na|do|dena)?|"
        rf"chahiye|(?:tai?yy?aa?r|ready|draft|design|create|generate|write|make|post|prepare) {_KAR}|{_KAR}|"
        rf"de(?:do|na)?|do){_END}")
FIND = (rf"(?:dh(?:oo?|u)n?dh?(?:o|na|do|iye|ke)?|khoj(?:o|na|do|iye)?|nikaa?l(?:o|na)?|la(?:o|na)|le aao|chahiye|"
        rf"(?:find|search|pata|shortlist) {_KAR}|dekh(?:o|na)?){_END}")
SEND = (rf"(?:bhej(?:o|na|do|iye|wao|dena)?|likh(?:o|na|do|iye|dena)?|bana(?:o|na|do)?|"
        rf"(?:send|draft|write|taiyaa?r|ready|email|mail) {_KAR}|{_KAR}|daa?l(?:o|na)?){_END}")
SHOW = rf"(?:dikha(?:o|na|do|iye)?|bata(?:o|na|do|iye)?|show {_KAR}|bol(?:o|do)?|suna(?:o|do)?|do|de do|dedo){_END}"
RAISE = rf"(?:badh?a(?:o|na|do|ni|iye)|increase {_KAR}|grow {_KAR}|improve {_KAR}|behtar {_KAR}){_END}"
DROP = rf"(?:hata(?:o|na|do|iye)?|nikaa?l(?:o|na|do)?|remove {_KAR}|delete {_KAR}|kaa?t(?:o|na)?|uda(?:o|do)?){_END}"

ABOUT = (r"(?:ke\s+baa?re\s+(?:mein|men|me|main|mai)|ke\s+upar|ke\s+topic\s+(?:par|pe)|ke\s+liye|par|pe|ka|ki|ke|"
         r"waa?l[aie]|related)")
ADJ = (r"(?:(?:ek|koi|kuch|na(?:ya|yi|ye|ye)|a(?:ch)?ch?h?[aie]|s[aie]|chh?ot[aie]|badh?iya|badiya|mast|zabardast|"
       r"sundar|professional|short|quick|nice|good|new|proper|solid|aur|pura|poora)\s+)*")
CH = r"(?P<{0}>instagram|insta|ig|linkedin|twitter|x)"
POST = r"(?:posts?|captions?)"
REEL = r"(?P<kind>reels?|photo dump|dump|carousel)"
MAIL = r"(?:e-?mail|mail|letter|chitthi|message)"
FOUND = (r"(?P<what>sponsors?|sponsorships?|funding|funders?|donors?|csr (?:companies|teams?)|companies|grants?|"
         r"competitions?|awards?|schemes?|hackathons?|fellowships?|opportunit(?:y|ies)|schools?|partners?|ngos?|colleges?|"
         r"institutes?|mentors?|press coverage|media coverage)")
IT = (r"(?:(?:is|us|ye|yeh|wo|woh|last|latest|pichh?l[aie])\s+)*(?:post|draft|caption|email|mail|text|ise|isse|isko|"
      r"isey|usko|use|ye|yeh|card)")
HOW = {"chhota": "shorter", "chota": "shorter", "chhoti": "shorter", "choti": "shorter", "chhote": "shorter",
       "short": "shorter", "shorter": "shorter", "kam": "shorter", "lamba": "longer", "lambi": "longer",
       "bada": "longer", "long": "longer", "simple": "simpler", "aasaan": "simpler", "asaan": "simpler",
       "aasan": "simpler", "easy": "simpler", "formal": "more formal", "professional": "more formal",
       "casual": "more casual", "friendly": "more friendly", "punchy": "punchier", "crisp": "crisper"}
THING = {"hashtag": "hashtags", "hashtags": "hashtags", "emoji": "emojis", "emojis": "emojis",
         "pehli line": "first line", "pehla line": "first line", "aakhri line": "last line", "akhri line": "last line",
         "last line": "last line", "first line": "first line", "number": "number"}
WORDS = (                                       # inside a topic: the words people mix in most
    (r"(?:hamare|hamari|hamara|humare|humari|apne|apni|apna)", "our"), (r"(?:mere|meri|mera)", "my"),
    (r"(?:bachchon|bachon|bachche|bacche|bachhe|bachche?)", "students"), (r"(?:ladkiyon|ladkiyan)", "girls"),
    (r"aur", "and"), (r"(?:naye|nayi|naya)", "new"), (r"(?:pichhle|pichle|pichhla|pichla)", "last"),
    (r"(?:agle|agla|agli)", "next"), (r"hafte", "week"), (r"mahine", "month"), (r"saal", "year"),
    (r"ke saath", "with"), (r"ke liye", "for"), (r"logon", "people"), (r"doston", "friends"),
    (r"(?:hone waa?l[aie]|aane waa?l[aie])", "upcoming"), (r"(?:sab|sabhi)", "all"),
)
LEAD = re.compile(r"^(?:(?:arthur|hey|hi|ok(?:ay)?|suno|sun|bhai|yaar|a?ch?chh?a|ji|please|pls|plz|zara|jara|"
                  r"ab|to|toh|aur|haan|mujhe|humein|hamein|hume|humko|hamko|mere liye|hamare liye|humare liye|"
                  r"jaldi(?: se)?|abhi|ek kaam karo)[\s,]+)+", re.I)
TAIL = re.compile(r"(?:[\s,]+(?:na|yaar|bhai|please|pls|plz|ji|arthur|jaldi(?: se)?|abhi|thanks|ok(?:ay)?|theek hai|"
                  r"kya))+$", re.I)


def _english(topic: str, *, past: bool = False) -> str:
    """A topic with the common Hindi words in English. The founder's own nouns and names stay as they are."""
    t = " ".join(topic.split()).strip(" ,.-")
    t = re.sub(r"^kal\s+(?:ke|ki|ka|waa?l[aie])\s+", "yesterday's " if past else "", t, flags=re.I)
    t = re.sub(r"^aaj\s+(?:ke|ki|ka|waa?l[aie])\s+", "today's ", t, flags=re.I)
    t = re.sub(r"^(?:ek|koi|kuch|naye?)\s+", "", t, flags=re.I)
    t = re.sub(r"^(.+?)\s+badh?ane$", r"growing \1", t, flags=re.I)
    for hindi, english in WORDS:
        t = re.sub(rf"\b{hindi}\b", english, t, flags=re.I)
    t = re.sub(r"^(?P<where>[\w' -]{2,40}?)\s+(?:mein|men|me)\s+(?:(?:hu[aie]|hui)\s+)?(?P<what>(?!and\b)\w.+)$",
               r"\g<what> in \g<where>", t, flags=re.I)
    t = re.sub(r"\s+(?:ke|ki|ka|waa?l[aie]|hu[aie]|hui)\b", "", t, flags=re.I)
    t = re.sub(r"\s+(?:mein|men)$", "", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" ,.-")


def _post(m: re.Match) -> str | None:
    g = m.groupdict()
    ch = next((g[k] for k in ("c1", "c2", "c3") if g.get(k)), "")
    topic = re.sub(rf"\s+(?:{ABOUT})$", "", g["t"].strip(), flags=re.I)
    if not ch:                                            # "robotics workshop ka instagram ke liye"
        tail = re.search(r"\s+(?:ka|ki|ke)?\s*(instagram|insta|linkedin|twitter)\s*(?:ke liye|par|pe)?$", topic, re.I)
        if tail:
            ch, topic = tail.group(1), topic[:tail.start()]
    topic = _english(topic)
    if len(topic) < 3 or re.fullmatch(r"(?:next|last|this|is)\s+week|instagram|insta|linkedin|twitter", topic, re.I):
        return None
    return f"make a{'n' if ch[:1].lower() == 'i' else ''} {ch + ' ' if ch else ''}post about {topic}"


def _reel(m: re.Match) -> str:
    kind = "photo dump" if "dump" in m.group("kind").lower() else m.group("kind").lower().rstrip("s")
    topic = _english(m.group("t") or "", past=True)
    return f"make a {kind}" + (f" from {topic}" if topic else "")


def _mail(m: re.Match) -> str:
    g = m.groupdict()
    kind = {"thank you": "thank you ", "thanks": "thank you ", "dhanyavaad": "thank you ", "invitation": "invitation ",
            "invite": "invitation ", "nimantran": "invitation ", "follow up": "follow-up ",
            "follow-up": "follow-up "}.get((g.get("k") or "").lower(), "")
    topic = _english(g.get("t") or "", past=True)
    if topic.lower() in ("thank you", "thanks", "dhanyavaad"):
        kind, topic = "thank you ", ""
    article = "an" if (kind or "email")[0] in "aei" else "a"
    who = re.sub(r"^(?:hamare|apne|sab|sabhi|saare)\s+", "our ", m.group("who").strip(), flags=re.I)
    who = _english(who) if re.search(r"\b(?:ke|ki|ka|mein)\b", who, re.I) else who
    return f"write {article} {kind}email to {who}" + (f" about {topic}" if topic else "")


def _find(m: re.Match) -> str:
    g, what = m.groupdict(), m.group("what").lower()
    where, why = _english(g.get("w") or ""), _english(g.get("t") or g.get("t2") or "")
    lead = "get " if "coverage" in what else "find "
    return lead + what + (f" in {where}" if where else "") + (f" for {why}" if why else "")


def _change(m: re.Match) -> str | None:
    how = HOW.get(m.group("how").lower())
    if how is None:
        return None
    little = re.search(r"\b(?:thod[aie]|zara|halka)\b", m.group(0), re.I)
    lot = re.search(r"\b(?:bahut|bohot|kaafi)\b", m.group(0), re.I)
    return f"make it {'a bit ' if little else 'much ' if lot else ''}{how}"


def _count(m: re.Match) -> str | None:
    if re.search(r"\b(?:kal|aaj|parso)\b", m.group(0), re.I):
        return None                                                       # one day's number is a report's business
    who = "sessions" if re.match(r"session|workshop", m.group("who"), re.I) else "students"
    span = next((s for p, s in ((r"mahine|month", " this month"), (r"saal|year", " this year"),
                                (r"hafte|week", " this week")) if re.search(rf"\b(?:{p})\b", m.group(0), re.I)), "")
    return f"how many {who} have we {'done' if who == 'sessions' else 'reached'}{span}"


RULES = [(re.compile(p, re.I), make) for p, make in (
    # -- posts, reels -------------------------------------------------------------------------------------
    (rf"^{CH.format('c1')}\s+(?:par|pe|ke liye)\s+(?P<t>.+?)\s+{ABOUT}\s+{ADJ}{POST}\s+{MAKE}$", _post),
    (rf"^(?P<t>.+?)\s+{ABOUT}\s+{ADJ}(?:{CH.format('c1')}\s+(?:(?:par|pe|ke liye|ka|ki)\s+)?)?{ADJ}{POST}\s+{MAKE}$",
     _post),
    (rf"^{ADJ}(?:{CH.format('c1')}\s+(?:(?:par|pe|ke liye|ka|ki)\s+)?)?{ADJ}{POST}\s+{MAKE}\s+(?P<t>.+?)\s+{ABOUT}$",
     _post),
    (rf"^{MAKE}\s+{ADJ}(?:{CH.format('c1')}\s+)?{POST}\s+(?P<t>.+?)\s+{ABOUT}$", _post),
    (rf"^{ADJ}(?:instagram\s+|insta\s+)?{REEL}\s+{MAKE}\s+(?P<t>.+?)\s+(?:se|{ABOUT})$", _reel),
    (rf"^(?:(?P<t>.+?)\s+(?:ki photos? se|se|{ABOUT})\s+)?{ADJ}(?:instagram\s+|insta\s+)?{REEL}\s+{MAKE}$", _reel),
    # -- email --------------------------------------------------------------------------------------------
    (rf"^(?P<who>.+?)\s+ko\s+{ADJ}(?P<k>thank you|thanks|dhanyavaad|invitation|invite|nimantran|follow[ -]up)\s+"
     rf"(?:(?:ka|ki|waa?l[aie])\s+)?{MAIL}\s+{SEND}(?:\s+(?P<t>.+?)\s+{ABOUT})?$", _mail),
    (rf"^(?P<who>.+?)\s+ko\s+(?P<t>.+?)\s+{ABOUT}\s+{ADJ}(?:(?P<k>thank you|thanks|invitation|follow[ -]up)\s+)?{MAIL}"
     rf"\s+{SEND}$", _mail),
    (rf"^(?P<t>.+?)\s+ke\s+(?:baa?re\s+(?:mein|men|me)|liye)\s+(?P<who>.+?)\s+ko\s+{ADJ}{MAIL}\s+{SEND}$", _mail),
    (rf"^(?P<who>.+?)\s+ko\s+{ADJ}{MAIL}\s+{SEND}(?:\s+(?P<t>.+?)\s+{ABOUT})?$", _mail),
    # -- finding ------------------------------------------------------------------------------------------
    (rf"^(?:(?P<w>[A-Z][\w-]+(?: [A-Z][\w-]+)?)\s+(?:mein|men|me|ke|ki|ka)\s+)?{ADJ}{FOUND}\s+{FIND}"
     r"(?:\s+(?P<t2>.+?)\s+ke liye)?$", _find),
    (rf"^(?P<t>.+?)\s+ke liye\s+(?:(?P<w>[A-Z][\w-]+(?: [A-Z][\w-]+)?)\s+(?:mein|men|me|ke|ki|ka)\s+)?{ADJ}{FOUND}\s+"
     rf"{FIND}$", _find),
    # -- plans, reports, stories, feedback ----------------------------------------------------------------
    (rf"^(?:(?:agle|is|next|this)\s+(?:hafte|week)\s+(?:ke|ka|ki|ke liye)\s+)?(?:instagram\s+)?(?:posts?|content)(?:"
     rf"\s+(?:ka|ki))?\s+(?:plan|calendar)\s+{MAKE}$", lambda m: "plan next week's posts"),
    (rf"^(?:agle|next)\s+(?:hafte|week)\s+(?:ke|ka|ki|ke liye)\s+{ADJ}(?:posts?|content)\s+(?:plan\s+)?{MAKE}$",
     lambda m: "plan next week's posts"),
    (rf"^(?:(?P<t>.+?)\s+{ABOUT}\s+)?{ADJ}(?:(?P<x>instagram|insta|social media|outreach|email|weekly|monthly)\s+)?"
     rf"(?:report|numbers)\s+(?:{MAKE}|{SHOW})$",
     lambda m: "give me a report on " + (_english(m.group("t") or "") + " " + (m.group("x") or "")).strip()
     + " numbers"),
    (rf"^(?P<t>.+?)\s+{ABOUT}\s+{ADJ}strategy\s+{MAKE}$", lambda m: f"make a strategy for {_english(m.group('t'))}"),
    (rf"^(?P<t>.+?)\s+{ABOUT}\s+{ADJ}(?P<k>story|article|blog|press release|press note)\s+{MAKE}$",
     lambda m: f"write a{'n' * (m.group('k')[0] in 'aA')} {m.group('k').lower()} about {_english(m.group('t'))}"),
    (rf"^(?P<t>.+?)\s+{ABOUT}\s+{ADJ}(?:feedback|raay)\s+(?:{MAKE}|{SHOW})$",
     lambda m: f"give me honest feedback on {_english(m.group('t'))}"),
    (rf"^(?P<t>.*?\b(?:followers|reach|visibility|awareness|presence|audience))\s+{RAISE}$",
     lambda m: f"increase {_english(m.group('t'))}"),
    # -- the newest draft ---------------------------------------------------------------------------------
    (rf"^(?:{IT}(?:\s+ko)?\s+)?(?:(?:thod[aie]|aur|zara|bahut|bohot|kaafi|halka|zyada|bhi|sa|si)\s+)*(?P<how>"
     rf"{'|'.join(HOW)})\s+(?:(?:sa|si)\s+)?(?:{_KAR}|bana(?:o|do|na)?|rakh(?:o|na)?|chahiye){_END}$", _change),
    (rf"^(?:{IT}\s+(?:se|ke|ki|ka|mein se|me se)\s+)?(?:(?:saare|sab|sabhi|ye|yeh|wo)\s+)*(?P<x>{'|'.join(THING)})"
     rf"(?:\s+ko)?\s+{DROP}$", lambda m: f"remove the {THING[m.group('x').lower()]}"),
    (rf"^(?:{IT}(?:\s+ko)?\s+)?(?:dobara|phir se|fir se|dubara|alag tarah se|naye tareeke se)\s+"
     rf"(?:likh|bana)\w*{_END}$",
     lambda m: "rewrite it"),
    (rf"^{IT}(?:\s+ko)?\s+(?P<w>.*(?:baje|subah|shaa?m|raat|kal|aaj|day|tomorrow|tonight|am|pm).*?)(?:\s+ko)?\s+"
     rf"(?:post|schedule|publish)?\s*(?:{_KAR}|daa?l(?:o|na)?){_END}$", lambda m: f"post it on {m.group('w')}"),
    # -- the team -----------------------------------------------------------------------------------------
    (r"^(?P<who>[A-Za-z][\w'-]+)\s+(?:ko|se)\s+(?:bol|keh|kah|bata)(?:o|na|do|iye)?(?:\s+(?:do|dena|dijiye))?\s+"
     r"(?:ki\s+)?(?P<w>.{3,})$",
     lambda m: f"ask {m.group('who').capitalize()} to "
     + re.sub(r"\b(\w+day|kal|\d{1,2}\s+\w+)\s+tak\b", r"by \1", m.group("w"), flags=re.I)),
    (rf"^(?P<w>.+?)\s+(?:ko\s+)?(?:meri|apni|my)\s+(?:to-?do\s+)?list\s+(?:mein|men|me|par|pe)\s+(?:daa?l|likh|rakh|add|"
     rf"jod)\w*(?:\s+{_KAR})?{_END}$", lambda m: f"add {m.group('w')} to my list"),
    # -- questions the records answer ---------------------------------------------------------------------
    (rf"^(?:(?:mere|hamare)\s+(?:paas|liye)\s+)?(?:approvals?\s+(?:mein|me)\s+)?(?:kya(?:\s+kya)?|kitne approvals?|"
     rf"approvals?)\s+(?:cheez(?:ein|e)?\s+)?(?:pending|waiting|baa?ki|ruk[aie])\s*(?:hua|hue|hai|hain|{SHOW})*$",
     lambda m: "what is waiting"),
    (rf"^(?:pending|baa?ki)\s+(?:approvals?|kaam|cheez(?:ein|e))\s+(?:{SHOW}|kya hai|kya hain)$",
     lambda m: "what is waiting"),
    (r"^(?:(?:is|iss)\s+(?:mahine|saal|hafte|month|year|week)\s+|ab tak\s+|abhi tak\s+|total\s+|humne\s+|hum\s+)*"
     r"kitn[ei]\s+(?P<who>bachch?h?e|bachch?on|bacche|students?|kids|sessions?|workshops?)\s+(?:ko\s+|tak\s+)?"
     r"(?:ab tak\s+|is \w+\s+)?(?:pahun?che?|padhay[ae]|sikhay[ae]|reach|cover|hu[ae]|kiy?e|aaye|jude|ho)\b.*$",
     _count),
    (r"^(?:(?P<d>aaj|kal)\s+)(?:mera |mere |mujhe |ka |ke )*(?:kya(?:\s+kya)?\s+(?:kaa?m|plan|schedule|karna|hona)"
     r"(?:\s+(?:hai|hain))?|(?:plan|schedule|agenda)\s+(?:kya hai|batao|dikhao))$",
     lambda m: f"what do i have {'today' if m.group('d').lower() == 'aaj' else 'tomorrow'}"),
    (r"^(?:kya\s+)?(?:kisi|kisi bhi lead)\s+(?:ne|ka)\s+(?:koi\s+)?(?:reply|jawaab|jawab)\s+(?:kiya|diya|aaya)(?:\s+"
     r"(?:hai|kya))*$", lambda m: "did anyone reply"),
    (rf"^(?:hamare\s+|saare\s+|sab\s+)?(?P<x>leads|reminders|team)\s+{SHOW}$",
     lambda m: {"leads": "list my leads", "reminders": "reminders", "team": "who is on the team"}[
         m.group("x").lower()]),
    (r"^(?:hamari\s+)?team\s+(?:mein|me)\s+kaun(?:\s+kaun)?\s+(?:hai|hain)$", lambda m: "who is on the team"),
    (rf"^meri\s+(?:to-?do\s+)?list\s+(?:{SHOW}|mein kya hai)$", lambda m: "my list"),
    (r"^(?:pichh?li|last)\s+meeting\s+(?:mein|me|ka|ki)\s+(?:kya(?:\s+kya)?\s+(?:hua|decide|baat|tay)\b.*|summary\s+.+)$",
     lambda m: "recap the last meeting"),
    (r"^(?:humne|hamne|hum ne)\s+(?P<t>.+?)\s+(?:ke baa?re (?:mein|me)|par|pe|ka)\s+kya\s+(?:decide|tay|final)\s+kiya"
     r"(?:\s+(?:tha|hai))?$", lambda m: f"what did we decide about {_english(m.group('t'))}"),
    (rf"^(?P<t>.+?)\s+ke\s+baa?re\s+(?:mein|me)\s+(?:kya\s+(?:pata|record|likha|info)\w*\s*(?:hai|hain)?|(?:sab\s+)?"
     rf"(?:kuch\s+)?{SHOW})$", lambda m: f"what do we know about {_english(m.group('t'))}"),
    (r"^(?:(?:sab|team|abhi)\s+)*(?:kaun\s+sa|kya(?:\s+kya)?)\s+kaa?m\s+(?:chal\s*rah[aei]|ho\s*rah[aei])\s+(?:hai|hain)$",
     lambda m: "what are we working on"),
)]


def to_english(text: str) -> str | None:
    """The same request in English, or None when this isn't Hinglish, isn't a request, or isn't clear."""
    raw = re.sub(r"\s+", " ", text or "").strip(" .!?,")
    if not 6 <= len(raw) <= 300 or not HINDI.search(raw) or NOT_A_REQUEST.search(raw):
        return None
    if re.match(r"[a-z][a-z ]{1,24}:", raw, re.I):                      # "notes: ...": a typed command
        return None
    said = LEAD.sub("", raw)
    for form in dict.fromkeys((TAIL.sub("", said), said)):
        for pattern, make in RULES:
            m = pattern.match(form)
            got = make(m) if m else None
            if got:
                return got
    return None
