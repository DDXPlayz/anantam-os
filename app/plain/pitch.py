"""Emails to organisations and people written by rules, for when Claude can't be reached at all (ADR-0022).

Short, honest and plain: who we are, why them, one question. No numbers but the confirmed ones, no promises, and
nothing about the founder's plans. A person approves every one, and the card says it was written without AI.
"""
from __future__ import annotations

import re

from app.plain.topics import topic_in

BY = "plain rules, no AI"
MIN_SESSIONS = 3                 # fewer than this is not worth a sentence about results

ASKS = {                         # audience -> (subject, what it could mean for both, the one question)
    "csr": ("Hands-on STEM for students, with {org}",
            "If education is part of your CSR work, there may be a good fit: support for materials and kits on your "
            "side, and on ours the work with students and a plain account of how it was used.",
            "Would you, or the right colleague, have 15 minutes for a first call?"),
    "foundation": ("Hands-on STEM learning: could this fit your work?",
                   "We would like to understand what you look for in the work you support, and tell you honestly where "
                   "ours fits and where it does not yet.",
                   "Would you be open to a short first call, or could you point us to the right person?"),
    "school": ("Hands-on STEM for your students",
               "Students learn by building something, testing it and improving it. What suits your school, and "
               "whether it suits it at all, is something we would work out with you.",
               "Could we speak for 15 minutes with you or the teacher who looks after science?"),
    "institute": ("Working together on hands-on STEM",
                  "Your students and faculty know things ours would love to learn, and mentoring younger students is "
                  "good practice for anyone who has to explain their work.",
                  "Would someone on your side be open to a short first conversation?"),
    "ngo": ("Hands-on STEM for the students you work with",
            "You know the students and what they need. We bring hands-on STEM. Together that could be more useful than "
            "either of us alone.",
            "Could we find 15 minutes to compare notes?"),
    "brand": ("An idea for {{org}} and young engineers",
              "Your products and your team's know-how would mean a lot to students who learn by making things, and "
              "it would be a real story about what your brand is used for.",
              "Is there someone we could talk to for 15 minutes?"),
    "media": ("Story idea: students who learn engineering by building",
              "There is a story in how students take to engineering when they are handed materials instead of a "
              "textbook. We can share what we do and answer questions. No child is named or shown without a "
              "guardian's permission.",
              "Would this interest you or a colleague on the education desk?"),
}
TOGETHER = ("Working together on hands-on STEM",
            "This is not a request for money. It is a question about whether we could do something useful together: "
            "your space, people or experience, and our work with students.",
            "Would you be open to a short first conversation?")


def campaign(audience: str, goal: str, *, org: str, about: str, signoff: str, sessions: int = 0, students: int = 0,
             partnership: bool = False) -> str:
    """The whole campaign in the format the outreach department reads (SUBJECT, BODY, FOLLOWUP1, FOLLOWUP2)."""
    subject, fit, ask = TOGETHER if partnership and audience in ("brand", "csr", "company", "other") else \
        ASKS.get(audience, TOGETHER)
    topic = topic_in(goal)
    about = about.replace("{", "").replace("}", "")
    results = (f" So far that is {sessions} sessions and {students:,} students, counting only what we have confirmed."
               if sessions >= MIN_SESSIONS and students else "")
    return (
        f"SUBJECT: {subject.format(org=org)}\nBODY:\nHi {{first_name}},\n\n"
        f"I am writing from {org}, {about}.{results}\n\n"
        f"Why {{org}} in particular: {{why_line}}\n\n"
        f"{fit}" + (f" We have {topic.name} in mind in particular." if topic else "")
        + f"\n\n{ask}\n\n{signoff}\n"
        f"FOLLOWUP1:\nHi {{first_name}},\n\nA short follow-up to my note about hands-on STEM for students. {ask} "
        f"If you are not the right person, a name would help us a lot.\n\n{signoff}\n"
        f"FOLLOWUP2:\nHi {{first_name}},\n\nThis is my last note on this. If the timing is wrong, that is completely "
        f"fine, and if it changes you can simply reply to this email.\n\n{signoff}")


def yours(why: str) -> str:
    """A note about an organisation turned towards them: "their CSR funds labs" becomes "your CSR funds labs"."""
    why = why.strip().rstrip(".")
    for a, b in ((r"they're", "you're"), (r"they've", "you've"), (r"they", "you"), (r"their", "your"),
                 (r"them", "you")):
        why = re.sub(rf"\b{a}\b", lambda m, b=b: b.capitalize() if m.group(0)[0].isupper() else b, why, flags=re.I)
    return why[:1].upper() + why[1:] + "." if why else ""


def letter(to: str, purpose: str, *, org: str, about: str, signoff: str) -> str:
    """One email to one person, from the founder's own words for it. What only they know is left in [brackets]."""
    name = re.sub(r"\s*\S+@\S+", "", to).strip(" ,<>()")
    title = re.match(r"(?:Mr|Mrs|Ms|Dr|Prof)\.? [A-Z][\w'-]+", name)
    person = re.fullmatch(r"[A-Z][a-z'-]+(?: [A-Z][a-z'-]+){0,2}", name)
    hello = f"Dear {title.group(0) if title else name if person else '[name]'},"
    kind, _, rest = purpose.partition(": ")
    if not rest:
        kind, rest = "", purpose
    said = yours(re.sub(r"\s+", " ", rest)).rstrip(".")
    said = said[:1].lower() + said[1:] if not re.match(r"[A-Z]{2}|[A-Z]\w+ [A-Z]|I\b", said) else said
    both = f"{kind} {said}".lower()
    vague = said in ("a short, friendly message", "a reply to your last message") or said == kind.lower()
    if re.search(r"\bthank|\bgrateful|\bgratitude", both):
        what = re.sub(r"^(?:thank(?:s|ing)?(?: you)?|saying thank you)(?: for)?\s*", "", said) if not vague else ""
        what = what or "[what you are thanking them for]"
        subject = f"Thank you from {org}"
        body = (f"Thank you for {what}.\n\nIt made a real difference to us. [One detail you remember about it.]\n\n"
                "We hope to stay in touch.")
    elif re.search(r"\binvit", both):
        what = re.sub(r"^(?:inviting (?:them |you )?(?:to )?|invitation(?: to)?|an? )\s*", "", said)
        subject = f"An invitation from {org}"
        body = (f"We would like to invite you to {what if not vague else '[what it is]'}.\n\n"
                "When and where: [date, time and place]\n\n"
                f"{org} is {about}. It would mean a lot to have you there. Could you let us know if you can come?")
    elif re.search(r"\b(?:sorry|apolog)", both):
        what = re.sub(r"^(?:(?:an? )?apolog\w*|sorry)(?: for| about)?\s*", "", said) if not vague else ""
        subject = f"An apology from {org}"
        body = (f"I am sorry about {what or '[what happened]'}.\n\n[What you are doing about it.]\n\n"
                "Thank you for your patience with us.")
    elif re.search(r"\bfollow[- ]?up|\blast message|\breply\b", both):
        subject = "Following up" if vague else f"Following up: {said}"
        body = (("I am following up on our last message." if vague else f"I am following up about {said}.")
                + "\n\n[What you would like them to do next.]\n\nThank you for your time.")
    else:
        subject = f"A note from {org}" if vague else said[:1].upper() + said[1:]
        body = (f"I am writing from {org}, {about}"
                + (".\n\n[What you would like to say.]" if vague else f", about {said}.\n\n[One or two details that "
                   "only you know.]")
                + "\n\nCould we speak for a few minutes at a time that suits you?")
    return f"SUBJECT: {subject[:90]}\nBODY:\n{hello}\n\n{body}\n\n{signoff}"
