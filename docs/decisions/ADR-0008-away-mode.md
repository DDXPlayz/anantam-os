# ADR-0008: Away mode and the daily digest

Date: 5 Dec 2026. Status: proposed (task F from the 2 Dec handoff); the urgency rules are the founder's to confirm.

## Decision

- "I'm away until Sunday" (also "for 3 days", or no date) turns on away mode for that founder. The date is the day
  they're back: away mode ends on its own at the start of that day, or when they say "I'm back".
- Away mode changes **who hears about the work, not what the work may do.** Mandates, standing approvals,
  autonomy, the gate and the router are untouched. Messages are held in `app/wiring_away.py`, between the outbox
  and the away founder's chat, never at the gate.
- Urgent items go out at once, marked "Urgent while you're away (reason)". The rules are plain regular
  expressions in `app/pa/away.py`, not an AI call, so an urgent item never waits on a free model's allowance:
  money, legal or registration, children, press, a lead asking for a call within 48 hours, system failures.
- Everything else is held and sent as one digest at the morning brief's time, instead of the brief.
- An acting founder ("acting founder: Name until 15/12", ADR-free since `wiring_team.py`) already holds founder
  access, so they keep getting the approval cards and the brief. The digest and the away reply name them.
- While the founder is talking to the PA (10 minutes after their last message), replies and the cards they ask
  for go out as normal.

## Consequences

- "Anything about children" is narrowed: Anantam's own post drafts mention students all the time, so a mention
  alone doesn't escalate. Words about a child's welfare or family (parent, guardian, safeguarding, consent, hurt,
  missing, complaint and similar) do. The founder should confirm this reading.
- Keyword rules will sometimes escalate something minor ("fee", "agreement"). That errs on the side of telling
  the founder, which is the safe direction.
- Held messages are stored in the journal (`away` record) so a restart doesn't lose them.
