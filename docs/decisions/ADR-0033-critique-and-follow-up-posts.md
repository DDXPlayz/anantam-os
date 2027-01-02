# ADR-0033: Ideas are attacked before they are drawn, and small messages get their own post

Date: 2027-01-01. Status: accepted. Builds on ADR-0032.

## Context

The first post made from one line with the thinking step was a school attendance register with Anantam marked present and an
empty row for "You". The founder liked the drawing and not the idea: who is "you", and present in what? The model that thought
of it had also judged it. "We are back", half of what he asked for, had become the smallest line, and nothing said so. He asked
for at least two rounds of critique and fixing, and for Arthur to remember, draft and schedule the follow-up post.

## Decision

- **A critic who is not told the reasons.** A separate call sees only what people will see and what was asked for. It says what a
  stranger would think the post is about, then what is wrong. The writer fixes that or takes another idea. Two rounds at least,
  three at most, all before anything is drawn. The draft shows what was fixed, or what is still wrong.
- Posts asked for in chat go through the same rounds in the studio. Claude, which writes alone and later, does the rounds inside
  its one reply and reports them.
- A person's own words are never changed by a fix. A fix with an unbacked number is not taken.
- **Messages are ranked.** A plan names every message in the request and exactly one main one. A message made small or left out
  gets a `follow_up`, added by the code if the model forgets.
- **Follow-up posts** (`app/wiring_follow_ups.py`). When the first post is approved, Arthur tells whoever made it, remembers the
  follow-up, drafts it a day ahead like any post asked for in chat, and plans its time. It then waits on the approval desk. If
  nobody approves it, it isn't posted. A follow-up never asks for another. It can be dropped, and undo brings it back.

## Consequences

- A post takes three to six short free calls instead of one or two, and is slower to appear. No paid route is involved.
- When no model is free for the critic, the draft says it had too little critique.
- A free model's critique is uneven. It catches what a stranger would trip over, not every weak idea. A person still decides.
- Posts drawn as a plain cover, without the design pack, have no idea to attack and ask for no follow-up.
