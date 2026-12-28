# ADR-0030: The learning loop: lessons from the founder, results as numbers, both in every prompt

Date: 2026-12-28. Status: proposed (built on branch `claude/grow-learning`; the founder reviews in the pull request).
Builds on ADR-0005 (graduated autonomy), ADR-0019 (recall), ADR-0025 (goals) and ADR-0029 (conversation first).
Another branch may add its own ADR-0030; if both land, renumber this one to the next free number.

## Context

An audit found that Arthur did not learn. A "Change" note or a rejection was stored on its one request and never
became a rule; only "remember:" preferences reached the departments, and only on the Claude paths (the free-model
caption, revision and post-request prompts never saw them). The analyst's report and best posting hour lived in
memory and were lost on a restart; outreach reply rates and opportunity outcomes adjusted nothing; a goal's "measure"
step counted Arthur's own activity (posts drafted, emails sent), not results. Critic notes were saved unconfirmed and
used by no department; meeting notes and the backlog were not in the shared context; the strategist saw 21 days.

## Decision

1. **Lessons from the founder** (`app/departments/lessons.py`, `app/wiring_learning.py`). A nightly job
   (`lessons_nightly`, 23:17 India time, the scheduler's usual registration) gathers, from the approval desk and the
   audit log, the last 14 days of evidence no proposal has used yet: "Change" notes with the draft before and the
   rewrite after, rejections with a reason, and vetoes of something sent on a standing approval. Clean-approval
   streaks (ADR-0005) are given as context. Evidence is grouped by department and action (`social/post:instagram`).
   A free model, through the router (`reason`, internal data only), proposes at most **3** rules in plain words, each
   resting on at least **2** pieces of evidence (one edit is about one draft; two that agree are a pattern). With no
   model free, notes that share their words become the rule in the founder's own wording.
2. **Each proposal is an approval card** (`OutboundAction("lesson", "system", tier=3)`: founder only, through the
   gate and the desk like everything else, never on autopilot). Approve: a verified fact of kind `standing_rule`
   under `org:rules`, with its scope and evidence count. Change: the founder's reply is the new wording and comes
   back as a new card. Reject: its evidence is never used again, and the same wording isn't suggested for 90 days.
   Contradiction checks work like "remember:": a near-copy of a preference or rule isn't proposed, a similar learned
   rule is replaced on approval, and "remember: ..." can replace a learned rule in the founder's own words.
3. **No rule loosens safety.** A rule that would skip or loosen an approval, the gate, consent, a face check, a daily
   cap or a review, post or send on its own, name or describe a child, or change numbers is refused when proposed,
   when reworded and again whenever rules are put in a prompt ("never skip the face check" is fine). Rules are added
   below each prompt's hard rules and say they never override them.
4. **Results as numbers** (`app/departments/results.py`, journal record `results`): per-post performance from the
   analyst (reach, likes, comments, saves, shares, type, hour, caption length, hashtag count), the analyst's report
   and best hour (restored at start-up), weekly email-funnel snapshots per campaign and per mandate (sent, opened:
   unknown, since opens aren't tracked, replied, positive replies, meetings, won), opportunity outcomes (applied is
   recorded when an application is submitted; shortlisted, won and lost by the founder: `opportunity won: <name>`),
   and goal outcomes: from a goal's start to 2 and then 4 weeks after it finished, against the same length of time
   before it started. The goal's "measure" step now reports results first, then our own activity.
5. **"What's working"**, weekly (Monday 09:31, after the analyst) and on request: median reach by post type, time of
   day, caption length and hashtag count, and reply rates by audience and by campaign email, each with its sample
   size. A difference is flagged only when both groups have at least **5 posts** (and the better median is at least
   **1.25x**) or at least **20 emails** (and the better rate is at least **1.5x** and **5 points** higher). The
   founder hears it only when something is flagged.
6. **Context** (`learning_context`, inside `org_context` / `pitch_context`, which now take the department): the
   approved rules for that department, the flagged numbers that concern it (post numbers for social, reply numbers
   for outreach and partnerships, marked as never to be quoted in a post), critic notes the founder acknowledged
   (a new Acknowledge button and `acknowledge critique`), goal outcomes, the last two meeting-note summaries and the
   department's open backlog, cut to **450 tokens**, rules first. The social department's prompts (Claude's and every
   free-model path: captions, revisions, post requests) carry the preferences and rules for social. The strategist
   sees outcomes over 90 days (activity stays at 21) and a 90-day results line. Arthur's conversation context gets the
   flagged numbers, learned rules and goal outcomes when a message is about them.

## Consequences

- Founder chat: `learned rules`, `drop rule 2`, `what's working`, `acknowledge critique`,
  `opportunity shortlisted|won|lost|applied: <name>`.
- Prompts are still constants in code; what changes is the context beneath them. Rewriting prompts themselves from
  results is left for later, behind the same approval card.
- Nothing new is sent outside: lesson cards go only to founders, all model calls go through the router at internal
  sensitivity, and participant data stays out (drafts never carry it; consent and face records are not evidence).
- A rejection by button carries no reason, so only "Change" notes, command-center rejections with a reason and vetoes
  teach. Asking "why?" after a rejection would teach more; the founder may want that.
