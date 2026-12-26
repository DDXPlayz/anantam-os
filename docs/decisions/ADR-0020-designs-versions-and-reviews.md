# ADR-0020: Every design, versions and reviews in the Social Studio

- Status: proposed
- Date: 2026-12-25
- Builds on: ADR-0018 (Social Studio and photo library), ADR-0019 (work board)

## Context

The private design pack grew past what Arthur's screens showed. It has eleven designs, a record of what the founder
thinks of each, and lessons it draws from their words. The studio offered six designs, kept no earlier version of a
post, had nowhere to say what is good or bad about a design, and posts asked for in chat went out with a plain cover
that the pack had no part in.

## Decision

1. **The pack is asked, not copied.** The list of designs, their standing and the lessons come from the installed pack
   (`app/studio/pipeline.py`: `standing`, `layouts`). Opinions are recorded with the pack's own tools and live in the
   pack's folder, so there is one record, and an older pack still draws.
2. **Try every design.** One post is drawn in all of them, one at a time and behind any real post in the queue. Picking
   one uses it. New words or photos throw the tries away, because they would show something that is no longer true.
3. **Versions.** The last eight drawn pictures of a post are kept with their words and photos. Going back restores
   them; the caption stays. When a photo's permission is withdrawn, a face is hidden or a photo is deleted, every
   earlier version that shows it is deleted as well.
4. **Reviews teach, they don't approve.** A review never changes or sends the post it is about. Only the founder can
   make a rule or keep and drop a whole design; others with the drafting right can comment. A dropped design is not
   picked again but can still be chosen by hand.
5. **Posts asked for in chat are drawn by the pack** when it is installed, and go to the approval desk by themselves.
   If the drawing fails or takes over six hours, the plain cover is used, as before.
6. **"Make a reel from yesterday's session"** and photo dumps are a capability (`social.photos`). They wait in the
   studio to be looked at, because photos were chosen for the person. With no photos from that day, Arthur says so
   rather than using others. "Write me a caption for the last session" is a post about the session on record.
7. **Setup shows what is missing to go live**, read from the real state, not from a list written by hand.

## Consequences

- Needs pack 1.9 or newer for Designs and reviews. 1.9.2 fixes the letter design, which broke its own tilt rule in
  about a third of posts.
- Trying every design takes about 40 seconds on the machine it was measured on, and does not use any AI.
- Not tried: Windows, a connected Instagram account, and the Claude designer from these screens.
- Covers for photos sent in chat after a session still use the plain brand cover.

Check: `tests/test_studio_designs.py`; with the real pack, `tests/e2e/studio_flow.js`.
