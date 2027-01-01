# ADR-0032: Every post is thought through before it is designed

Date: 2027-01-01. Status: accepted.

## Context

A studio post began with its words, and the design was whichever ready-made one had not been used lately. The founder's
verdict on the New Year posts was that a template had been filled in, and then that his own example had been handed back to
him. He asked for one step that always comes first: brainstorm, choose an idea, plan a structure that suits that type of post,
and let the picture, its words and the caption all follow from it. He will not be supplying the ideas.

## Decision

- `app/studio/thinking.py` holds the step: types of post with what each must do, structures ("frameworks") an idea can need,
  the instructions, and the check on what comes back. It contains no brand values and nothing from the private design pack.
- The model thinks and writes in **one** reply, so the words come from the idea. A plan needs at least three different ideas,
  one chosen with a reason, and a structure. A reply without that is sent back once. Posts asked for in chat do the same.
- The framework picks the design, among those the installed pack has and the photographs allow. A design a person picked wins.
- The request's words are intent, not copy, unless it says they are exact.
- The draft shows the idea, the reason and what else was considered, as the first of its checks.
- With no model free, the type of post picks a suitable structure by rules, and the draft says that no idea was thought up.
- `before` and `after` are drawn on the picture, so numbers in them are held to the same rule as the words.

## Consequences

- Replies are longer, so the token limits went up; a post can cost two free calls where it cost one. No paid route is involved.
- The check can tell that thinking was done, not that the idea is good. A person still reviews every post.
- An idea that needs its own picture ("symbol") is best drawn by the AI designer; a ready-made design only stands in, and the
  draft says so.
- Pack 2.0 adds the `turn` and `pass` designs. Older packs still work and simply have no design for those two structures.
