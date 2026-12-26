# ADR-0029: Conversation first, rules as shortcuts

Date: 2026-12-26. Status: proposed (built on branch `claude/prod-convo`; the founder reviews in the pull request).
Changes ADR-0021 (everyday talk) and the speech-act defaults of Blueprint V2.2 section 8.

## Context

A.R.T.H.U.R. is the founder's only endpoint, and the founder wants it conversational: able to take part in a
discussion and make recommendations. It wasn't. After the command handlers, anything the speech-act rules couldn't
place became "brainstorm": a message over 25 characters was filed on the backlog with "Noted as an idea, nothing
decided", so "I'm worried about Friday's meeting" got filed. The answer prompt allowed only the status, so advice and
general questions got "I don't have it yet". Chat history was six AI-answered exchanges in memory, lost on restart,
and every turn sent the whole status (Groq's free tier is 200k tokens a day). Loose rules started workflows: "we
did ..." opened a session report and "final" or "approve" anywhere opened a decision read-back.

## Decision

1. **The default is conversation.** A message no rule places is a `STATEMENT` and gets a conversational reply
   (`brain.converse`). Nothing is filed, started or decided.
2. **Discussion mode.** Asks for an opinion, advice, pros and cons, "should we ...?", or thinking aloud ("I'm
   worried ...", "I'm thinking about ...") are `DISCUSSION`. `brain.discuss` asks one clarifying question when one
   fact would change the advice, otherwise weighs the options and recommends with reasons and the main risk. It uses
   a reasoning route first (the Claude lane when it's on, otherwise a free model), then a conversational one, always
   through the router. Org facts come only from the records; general knowledge is allowed and labelled. It may suggest
   and give feedback but never plans, schedules or assigns the founder's sessions; the boundary check still runs first.
3. **Ideas are filed only when clearly offered** ("idea: ...", "what if we ...", "we should ...", "how about ...").
   They are still talked about, and the reply says they were noted and nothing is decided.
4. **Conversation memory** (`app/pa/conversation.py`). Every turn, a model's or a command's, is kept in short form per
   person in the server's SQLite journal (record kind `chat`), so it survives restarts. A call sees the last 12
   messages (at most 1,200 tokens), a rolling summary of older turns (folded 12 at a time by a free `summarise`
   route, or plain lines without one), and the last item referred to. Turns about sessions, photos, consent or
   guardians are kept on the server only: a model sees a placeholder instead, and the summary leaves them out.
5. **A slice of context per message** (`context_for`): the core status (date, confirmed counts, approvals, jobs), the
   status sections the message's words are about, the records recall finds, standing preferences, recent results and
   (for discussion) recent decisions, under 700 tokens. "status" still shows everything. Each call has a hard budget
   of 3,000 input tokens: the oldest history goes first, then context lines; the rules are never cut.
6. **Workflow rules need clear wording.** A session report needs an activity word with a completion or past-tense
   verb, or a number of students who came; a question or a future cue is never a report. "The workshop was amazing"
   is only fairly clear, so Arthur asks "Is that a report ...?" before the intake records anything. A decision needs
   a real marker ("decided:", "we decided", "we're going with", an imperative "approve ...") and is never a question
   or thinking aloud. "Cancelled/postponed" changes a session only when it is about one.
7. **"It" follows the conversation.** The draft a card showed or a tap was on becomes what "make it shorter" or
   "post it on Friday" means, while it is still waiting; otherwise the newest draft, as before.
8. **Without AI**, a statement or discussion gets one short line saying no AI service is answering, and commands work.

Unchanged: approvals, the gate, read-backs before decisions and commitments, intake confirmation, data-class routing,
and "never plans the founder's sessions".

## Consequences

- More messages reach a model (statements used to be filed silently). The per-message slice and budget keep each call
  smaller than before; a busy day still spends free-tier tokens, and the summary costs one small call per 12 turns.
- The rules are English and some Hinglish; other phrasings fall through to conversation, which is the safe side.
- Discussion quality depends on the route that answers; it has only been tested with scripted router answers.
- Chat turns are stored on the server in plain text, like the rest of the journal; sensitive ones are marked by
  keyword and by flow (reports, media), which can miss a name typed in an ordinary sentence.
