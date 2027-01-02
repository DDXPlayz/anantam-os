"""The PA's answers to questions, conversation, discussion, research requests, instructions and ideas (ADR-0029).

Facts about the organisation come only from its own records (a compact slice of status and memory per message); if
they aren't there, the PA says so and never invents them. General knowledge is allowed for explanations and advice,
and is labelled. In discussion the PA weighs options and recommends, but never plans, schedules or assigns the
founder's sessions. Research says it isn't live web search. Instructions and ideas are filed to the right
department's list so nothing is lost.
"""
from __future__ import annotations

from app.config import Settings, settings
from app.core.facts import Sensitivity
from app.pa.conversation import fit
from app.pa.persona import VOICE
from app.router.policy import CallResult, Priority, Router

HELP = """I'm A.R.T.H.U.R., Anantam's assistant. Just talk to me normally ("Arthur, ..." works too; in a team
group I only answer when you start with my name). These shortcuts also work:

Ask for work: "make a post about ...", "find grants we can apply for", "write an email to Asha at Acme about ...",
  "find us sponsors", "press coverage for ...", "critique our pitch", "make a strategy to ...", "how are our posts
  doing". Each starts as a numbered item: "work" lists them, "W12" shows one, "retry W12", "cancel W12".
Goals: "increase our visibility over the next month" → the steps are chosen for the goal, and departments build
  on each other's work. "goal: ..." starts one in any words. "goals", "G3", "add grants to G3", "skip W4", "stop G3".
  Drafts still come to you before anything goes out.
Memory: "remember: never use exclamation marks" → every department follows it. "what do you remember", "forget 2",
  "what do we know about Acme" (by meaning too, not only the words), "memory status".
Learning: when your edits or rejections repeat, I suggest a standing rule for you to approve. "learned rules",
  "drop rule 2", "what's working" (our own numbers, with sample sizes), "acknowledge critique",
  "opportunity won: <name>".
Reports: "session done, about 30 kids" (with photos or a voice note) → I record it, ask you to confirm, then
  draft posts and a reel for approval.
Upcoming: "workshop at X school on 5/12" → I note it and check in afterwards.
Decisions: "decided: ..." → I read it back before recording.
Programme: "programme: how it works now" → every department uses it.
Meeting notes: "notes: ..." or send the meeting's transcript file (Google Meet, Tactiq: .txt, .vtt, .docx)
  → decisions to confirm and items for each department.
Leads: "lead: Org | email | kind | why they fit | name", "leads", "campaign: name | audience | goal",
  then "won: Org | what they agreed", "lost: Org", "lead note: Org | note".
Partners: "partners", "partner: Org | kind | what was agreed | contact", "partner note: Org | what they said",
  "partner brief: Org" before you talk to them, "partner ended: Org".
Past work: "track record" to see what I know, "confirm track record" so stories and pitches can use it,
  "blog: hackathon" for a look back at one activity.
Opportunities: "opportunity: https://..." → I read the page and suggest what fits; later
  "result: name | won / shortlisted / not selected" (a win gets a celebration post for approval).
Growth: I propose standing approvals ("Can I email 100 CSR teams a day for 30 days?") and run them end to end.
  "growth" shows them with their numbers, "grow" asks for new proposals now, "pause mandate sponsorship",
  "resume mandate sponsorship", "meeting: Org | Thu 4pm" when a lead agrees to meet.
On my own: after 10 routine posts in a row approved without changes I ask to handle them myself; then each
  comes as a heads-up with a Stop button. "autonomy" shows what I do alone, "manual" takes it all back.
  Healthy mandates renew themselves after a heads-up ("Don't renew" stops it).
Trends: "trends" → formats and reel sounds working this week, plus awareness days coming up.
Quick look: "status". My own health: "health" (I also tell you myself when something breaks).
Reminders for yourself: "remind me to call Priya tomorrow at 5pm", "remind me in 20 minutes to ...", "every Monday
  at 9 remind me to ...", "reminders", "cancel reminder 1", "move reminder 1 to 6pm".
Your list: "add buy markers to my list", "my list", "done 1".
Everyday questions: "what do I have today", "how many kids have we reached", "any replies", "who is on the team".
Corrections: "actually it was 45 students", "make it shorter", "post it on Friday at 6pm" (the newest draft),
  "say that again", "undo" (your last step), "what can you undo".
Jobs for the team: "ask Asha to print the posters by Friday".
Pages: a photo with "read this", or a PDF, and I read it here on your computer. Then "notes from this page",
  "keep this page as Rent letter", "pages", "find rent in my pages", "forget page 2".
Look things up: "weather in Noida on Friday", "will it rain tomorrow", "air quality", "headlines",
  "news about robotics", "500 dollars in rupees", "look up photosynthesis" (Wikipedia).
Consent: "consent: last session | social" once every student's guardian form is signed (faces stay blurred
  until then); "consent withdrawn: last session" to undo; "delete photos: last session" if a parent or
  school asks (originals with faces are deleted automatically after 90 days anyway).
Your jobs: "jobs". Dashboard: "dashboard". Pipelines: "new pipeline: name | department | goal", "pipelines".
Accounts: "new account: Name | role" (I give you an invite code to send them), "give Name: handle leads",
  "take from Name: approve routine posts", "access Name", "new role: event lead = view posts, handle leads",
  "roles", "permissions".
Mailbox: "mailbox" or "mailbox sponsorship" (possible leads, follow-ups, replied, ignored, bounced);
  "email batch" shows tomorrow's emails for approval.
Team: "team", "team add: Name | telegram:123 | role", "team remove: Name",
  "acting founder: Name until 15/12".
Safety: "pause posting", "pause outreach", "pause everything", "resume".
Talk it through: tell me what's on your mind, ask "what do you think about ...", "pros and cons of ...", "should we
  ...?" and I'll weigh it up and recommend, from our own records and (labelled) general knowledge. "idea: ..." or
  "what if we ..." also notes the idea for the strategist. I remember our recent conversation.
Questions: ask me anything about Anantam's status, or "research ...".
I never plan or schedule your sessions: those are yours."""

ANSWER_PROMPT = """You are the personal assistant of the founder of {org}. Answer the question.
Anything about {org} itself (its numbers, sessions, people, leads, partners, plans, decisions, results) comes ONLY
from the STATUS below and the conversation so far. If it isn't there, say plainly that you don't have it yet and what
would let you answer. Never invent numbers, names, dates or outcomes about {org}.
A general question (how something works, what a term means, common practice) you may answer from general
knowledge; say so briefly, e.g. "(general knowledge)". Be brief (under 100 words) unless asked for detail.
Reply in the language of the question (English, Hindi or Hinglish)."""

DISCUSS_PROMPT = """The person wants your view: an opinion, advice, a comparison, or help thinking something through.
Engage like a trusted chief of staff in a real discussion:
- If one missing fact would change your advice, ask exactly one short clarifying question and stop there.
- Otherwise weigh the realistic options (two or three), say clearly which you recommend and why, and name the main
  risk or what would change your mind. If they shared a worry, acknowledge it in a few words first.
- What you say about {org} comes only from the STATUS and the conversation (facts, decisions, preferences, track
  record, recent results); never invent its numbers, names, dates or outcomes. Where you lean on general knowledge
  or common practice, say so ("generally", "(general knowledge)").
- You may suggest ideas and give feedback, but you never plan, schedule or assign the founder's sessions or
  programmes: those decisions are the founder's. Nothing is recorded as decided from this reply.
- Plain sentences, no headings. Under 160 words unless asked for detail. Reply in the language of the message."""

CONVERSE_PROMPT = """Reply to what they actually said, the way a thoughtful person would in conversation: listen
first, keep it natural, and ask a question back when it helps. If they are thinking aloud, engage with the thought.
You can't take actions in this reply: if they seem to want something done, say how to ask for it (for example
"make a post about ..."). Never say something was done, saved or scheduled unless the NOTE says so."""

IDEA_NOTE = "This idea has been saved on the strategy to-do list for the strategist's weekly round; nothing is decided."
IDEA_PROMPT = """They offered an idea. Engage with it briefly: one thing that's promising about it, and one question
or risk worth thinking about (using the STATUS where it helps). Mention in passing that it's been noted. Never plan
or schedule the founder's sessions or programmes. Under 80 words."""

RESEARCH_PROMPT = """You help {org}, {about}. Answer the research request
from general knowledge in under 200 words, as short bullets. Say where facts may be out of date and name the kind
of source to check (e.g. the official website). Never invent statistics, names of people or deadlines.
Reply in the language of the request (English, Hindi or Hinglish)."""

ROUTE_PROMPT = """Which department should handle this instruction? Reply with one word only:
social, outreach, partnerships, opportunities, strategy, programme or other."""

DEPARTMENTS = {"social", "outreach", "partnerships", "opportunities", "strategy", "programme", "other"}


def _ask(router: Router | None, capability: str, sensitivity: Sensitivity, system: str, user: str,
         max_tokens: int = 400, history: list[dict] | None = None) -> str | None:
    if router is None:
        return None
    messages = [{"role": "system", "content": system}] + list(history or []) + [{"role": "user", "content": user}]
    res = router.call(capability, sensitivity, {"messages": messages, "max_tokens": max_tokens},
                      priority=Priority.INTERACTIVE)
    if isinstance(res, CallResult) and isinstance(res.output, str) and res.output.strip():
        return res.output.strip()
    return None


def _with_summary(system: str, summary: str) -> str:
    return system + (f"\n\nEarlier in this conversation (summary):\n{summary}" if summary else "")


def _talk(router: Router | None, capabilities: tuple[str, ...], system: str, status: str, text: str, label: str,
          history: list[dict] | None, summary: str, max_tokens: int, note: str = "") -> str | None:
    """One conversational call (the first capability that answers), kept under the per-call token budget."""
    system = _with_summary(system, summary)
    hist, status, text = fit(system, list(history or []), status, text)
    user = f"STATUS:\n{status}\n\n" + (f"NOTE: {note}\n\n" if note else "") + f"{label}: {text}"
    for capability in capabilities:
        out = _ask(router, capability, Sensitivity.INTERNAL, system, user, max_tokens, history=hist)
        if out:
            return out
    return None


NO_AI = ("I can't think that one through: no AI service is answering right now. Commands still work: 'status', "
         "'what do I have today', 'list my leads', 'reminders', 'what do we know about ...' or 'help'.")


def answer(router: Router | None, org_name: str, status: str, question: str, who: str = "",
           history: list[dict] | None = None, summary: str = "", records: str | None = None) -> str:
    system = VOICE.format(org=org_name, address=who or "the founder") + "\n\n" + ANSWER_PROMPT.format(org=org_name)
    out = _talk(router, ("converse",), system, status, question, "QUESTION", history, summary, 400)
    if out:
        return out
    found = (records if records is not None else status.split("Today: ", 1)[0]).strip()
    return (found + "\n\n" if found else "") + NO_AI


def converse(router: Router | None, org_name: str, who: str, status: str, text: str,
             history: list[dict] | None = None, summary: str = "", note: str = "") -> str | None:
    """Open conversation in A.R.T.H.U.R.'s voice, grounded in the real status. None when no AI route is free.

    `history` holds the earlier turns of this chat (oldest first), so a follow-up like "and the second one?" works;
    `summary` covers older turns; `note` tells the model what was really done (e.g. an idea was filed)."""
    system = VOICE.format(org=org_name, address=who) + "\n\n" + (IDEA_PROMPT if note == IDEA_NOTE else CONVERSE_PROMPT)
    return _talk(router, ("converse",), system, status, text, "MESSAGE", history, summary, 300, note)


def discuss(router: Router | None, org_name: str, who: str, status: str, text: str,
            history: list[dict] | None = None, summary: str = "") -> str | None:
    """Discussion and recommendation mode. A reasoning route first (it may be the Claude lane when it's on), then
    the conversational routes. None when no AI route is free."""
    system = VOICE.format(org=org_name, address=who) + "\n\n" + DISCUSS_PROMPT.format(org=org_name)
    return _talk(router, ("reason", "converse"), system, status, text, "MESSAGE", history, summary, 450)


def research(router: Router | None, request: str, brand: Settings = settings) -> str:
    out = _ask(router, "reason", Sensitivity.INTERNAL,
               RESEARCH_PROMPT.format(org=brand.org_name, about=brand.about), request, 500)
    if out is None:
        return "No AI route is free right now, so I've saved this to research later."
    return out + "\n\n(General knowledge, not a live web search: check the official source before acting.)"


def department_for(router: Router | None, instruction: str) -> str:
    out = _ask(router, "classify", Sensitivity.INTERNAL, ROUTE_PROMPT, instruction, 5)
    word = (out or "other").strip().lower().strip(".")
    return word if word in DEPARTMENTS else "other"
