"""Posts written by rules: different each time, about what the session or the request was really about.

A post is an opening, a thought and a closing line. Each part is chosen from several, taking the one used longest ago
in the recent posts, so the same words don't come round again until all the others have had a turn.
"""
from __future__ import annotations

import re
import zlib
from collections.abc import Sequence

from app.plain.topics import Topic, topic_in

X_LIMIT = 270

SESSION_COUNT_TOPIC = (
    "{n} students, one session, one subject: {topic}.",
    "{n} students joined our session on {topic}.",
    "Our latest session was about {topic}, with {n} students in the room.",
    "What we worked on this time: {topic}. Who came: {n} students.",
    "{Topic}, with {n} students and a lot to try.",
)
SESSION_COUNT = (
    "{n} students joined our latest session.",
    "{n} students, one session, learning by making.",
    "Another {org} session done, with {n} students in the room.",
    "This time, {n} students came to build, test and ask why.",
    "One more session on the board. {n} students took part.",
)
SESSION_TOPIC = (
    "Our latest session was about {topic}.",
    "What we worked on this time: {topic}.",
    "{Topic}: that was the subject of our latest session.",
    "Another {org} session done, this one on {topic}.",
)
SESSION = (
    "Another {org} session done.",
    "One more session on the board.",
    "One more session of building, testing and asking why.",
    "Our latest session is done, and the next questions are already here.",
)
MAKING = (
    "We start with something to build, because the questions come faster when your hands are busy.",
    "Sketch it, build it, test it, improve it. Then do it again, because the second try is where it gets interesting.",
    "Nobody learns engineering by watching. You learn it the moment something you made does not work yet.",
    "The goal is never a perfect model. It is a student who can say what they would change next.",
    "You do not need a big lab to think like an engineer. You need a problem, some materials and room to get it wrong.",
    "The best sound in a workshop is someone saying \"wait, let me try that again\".",
)
CLOSE = (
    "What was the first thing you ever built? Tell us below.",
    "Know a teacher who would enjoy this? Send it to them.",
    "Follow along to see what gets built next.",
    "If you would like to help more students learn this way, send us a message.",
    "Which part would you have tried first?",
)
PARTNER = (
    "If your organisation supports work like this, we would like to hear from you.",
    "We are always glad to meet schools, companies and foundations who care about this. Write to us.",
    "If hands-on STEM matters to your team, let us talk about what we could do together.",
    "Working on education in your organisation? We would be glad to compare notes.",
)

ASIDE = {
    "thanks": ("Work like ours runs on people who show up. You did, and it made a difference.",
               "It is easy to say you care about education. You gave it your time and attention.",
               "None of this happens alone. We are grateful, and we will not forget it."),
    "volunteers": ("You do not have to be an engineer. You have to be patient, curious and happy to say \"let's find "
                   "out\".",
                   "If you can explain one thing well and listen even better, you will fit right in.",
                   "An extra pair of hands means a student who gets help at the moment they need it."),
    "festival": ("May the lights, the food and the arguments over the last sweet all be good ones.",
                 "Take a break, be with your people, and come back with a new question.",
                 "To every student, teacher and volunteer who learns with us: enjoy the day."),
    "win": ("Behind every result there are versions that did not work. Those deserve some of the credit too.",
            "The result is one line. The work behind it was a lot longer, and that is the part we are proud of.",
            "Celebrate first. Then ask what we would do differently next time."),
    "upcoming": ("Come with questions. Leave with something you made, and probably more questions.",
                 "Expect to build, to test, and to change your mind at least once.",
                 "No experience needed. Curiosity is enough."),
}
ASIDE_CLOSE = {
    "thanks": ("Thank you, from all of us at {org}.", "With thanks, the {org} team.",
               "If you know someone who helped, tag them here."),
    "volunteers": ("Interested? Send us a message.", "Message us and we will tell you more.",
                   "Know someone who would be good at this? Tag them."),
    "festival": ("With love, the {org} team.", "From all of us at {org}.", "See you soon, from everyone at {org}."),
    "win": ("Say well done in the comments.", "To everyone who helped: this one is yours too.",
            "Thank you for cheering us on."),
    "upcoming": ("Want to know more? Send us a message.", "Tell a friend who would enjoy it.",
                 "Questions? Ask us below."),
}
OPEN_TOPIC = (
    "{Topic}.",
    "Let's talk about {topic}.",
    "Something we care about at {org}: {topic}.",
    "A few words on {topic}.",
)
FESTIVALS = (r"diwali|deepavali|holi|eid(?: mubarak)?|christmas|new year|navratri|dussehra|durga puja|pongal|onam|"
             r"lohri|baisakhi|raksha bandhan|rakhi|janmashtami|ganesh chaturthi|gurpurab|independence day|republic day|"
             r"teachers'? day|children'?s day|women'?s day|engineers'? day|science day")
KINDS = (
    ("thanks", r"^(?:a |big |huge )*(?:thank(?:s| you|ing)?|gratitude)\b"),
    ("volunteers", r"\b(?:volunteers?|mentors?|interns?)\b.*\b(?:wanted|needed|need|join|call|looking|hiring|apply)\b|"
                   r"\b(?:need|looking for|hiring|call for|join us as|recruiting|want)\b.*\b(?:volunteers?|mentors?|"
                   r"interns?)\b"),
    ("festival", rf"^(?:happy |merry |wishing (?:everyone |you |all )?(?:a )?(?:happy )?)?(?:the )?(?:{FESTIVALS})$"),
    ("win", r"\b(?:won|winn?(?:er|ers|ing)|win|awards?|prizes?|first place|champions?|selected|finalists?|results?)\b"),
    ("upcoming", r"\b(?:upcoming|next (?:week|month|session|workshop)|tomorrow|coming (?:soon|up)|registrations?|"
                 r"register|sign ?ups?|on (?:mon|tues|wednes|thurs|fri|satur|sun)day)\b"),
)
VERB = re.compile(r"\b(?:is|are|was|were|has|have|had|won|did|does|do|can|will|got|went|made|built|need|should|"
                  r"joined|visited|learn(?:ed|t)?|launched|started|finished|completed)\b", re.I)


def _fragments(option: str) -> list[str]:
    return [f.strip().lower() for f in re.split(r"\{\w+\}", option) if len(f.strip()) > 5] or [option.strip().lower()]


def pick(options: Sequence[str], recent: Sequence[str], seed: str) -> str:
    """The option used longest ago. `recent` is newest first; one never used wins, and the seed breaks a tie."""
    seen = [" ".join(t.lower().split()) for t in recent]

    def age(option: str) -> int:
        parts = _fragments(option)
        return next((i for i, t in enumerate(seen) if all(p in t for p in parts)), len(seen))
    return max(options, key=lambda o: (age(o), zlib.crc32((seed + o).encode())))


def _tags(hashtags: str, topic: Topic | None, most: int = 4) -> str:
    tags = hashtags.split()
    if topic is not None and topic.tag.lower() not in (t.lower() for t in tags):
        tags = [*tags[:most - 1], topic.tag]
    return " ".join(tags)


def _join(channel: str, opening: str, thought: str, close: str, tags: str, who: str) -> str:
    if channel == "linkedin":
        return "\n\n".join(p for p in (opening, thought, who, close, tags) if p)
    if channel == "x":
        tag = tags.split()[0] if tags else ""
        for parts in ((opening, thought), (opening,)):
            text = " ".join([*parts, tag]).strip()
            if len(text) <= X_LIMIT:
                return text
        return opening[:X_LIMIT - 1 - len(tag)].rsplit(" ", 1)[0].rstrip(" ,;:") + "… " + tag
    return "\n\n".join(p for p in (f"{opening} {thought}", close, tags) if p)


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def session_post(org: str, about: str, hashtags: str, channel: str, *, count: int | None, note: str,
                 recent: Sequence[str] = (), seed: str = "") -> str:
    """One confirmed session. `count` must be the confirmed number; the note only tells us the subject."""
    topic = topic_in(note, happened=True)
    openings = (SESSION_COUNT_TOPIC if count and topic else SESSION_COUNT if count else
                SESSION_TOPIC if topic else SESSION)
    opening = pick(openings, recent, seed)
    if count == 1:
        opening = opening.replace("{n} students", "{n} student")
    words = {"n": count, "org": org, "topic": topic.name if topic else "", "Topic": _cap(topic.name) if topic else ""}
    thought = pick(topic.lines if topic else MAKING, recent, seed)
    if topic and all(line.lower() in " ".join(" ".join(recent).lower().split()) for line in topic.lines):
        thought = pick(MAKING, recent, seed)                 # both lines on this subject were used lately
    return _join(channel, opening.format(**words), thought,
                 pick(PARTNER if channel == "linkedin" else CLOSE, recent, seed),
                 _tags(hashtags, topic), f"{org} is {about}." if about else "")


def kind_of(topic: str) -> str:
    return next((k for k, p in KINDS if re.search(p, topic.strip(), re.I)), "")


def topic_post(org: str, about: str, hashtags: str, channel: str, topic: str, *, recent: Sequence[str] = (),
               seed: str = "") -> str:
    """A post someone asked for. Their own words for it are kept; nothing about it is made up."""
    said = re.sub(r"\s+", " ", topic).strip().rstrip(".!,;: ")
    kind, subject = kind_of(said), topic_in(said)
    asks = said.endswith("?") or bool(re.match(r"(?:why|how|what|when|where|who|which)\b", said, re.I))
    if kind == "festival":
        day = re.sub(r"^(?:happy |merry |wishing (?:everyone |you |all )?(?:a )?(?:happy )?)", "", said, flags=re.I)
        day = " ".join(_cap(w) for w in day.split())
        opening = f"{'Merry' if day.lower() == 'christmas' else 'Happy'} {day} from {org}!"
        if day.lower().endswith("mubarak"):
            opening = f"{day} from {org}!"
    elif kind or VERB.search(said) or asks or " " not in said:
        opening = _cap(said) + ("" if said.endswith("?") else ".")
    else:
        low = said if re.match(r"[A-Z]{2}|[A-Z]\w+ [A-Z]", said) else said[:1].lower() + said[1:]
        opening = pick(OPEN_TOPIC, recent, seed).format(topic=low, Topic=_cap(said), org=org)
    thought = pick(ASIDE.get(kind) or (subject.lines if subject else MAKING), recent, seed)
    close = pick(ASIDE_CLOSE.get(kind) or (PARTNER if channel == "linkedin" else CLOSE), recent, seed).format(org=org)
    return _join(channel, opening, thought, close, _tags(hashtags, subject), f"{org} is {about}." if about else "")


def more_lines(text: str) -> list[str]:
    """True lines that fit this post and aren't in it yet, for "make it longer"."""
    topic, low = topic_in(text), text.lower()
    return [x for x in ((topic.lines if topic else ()) + MAKING) if x.lower() not in low]
