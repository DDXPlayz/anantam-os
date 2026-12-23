# ADR-0018: The Social Studio and the photo library

Date: 2026-12-23. Status: accepted (built; the founder reviews in the pull request).

## Context

The founder wants to drop hundreds of photos from any event at once and have them looked at, dated, sorted, scored and
kept in one labelled drive that the design pipeline can use, with a full studio on screen. The design pipeline is a
separate private pack (brand marks, layouts, an AI designer). The photos show children. This repository is public.

## Decision

1. **The photo library is a plain folder with a small index** (`app/studio/library.py`). Files sit in
   `library/<year>/<day event>/`, named by date, event and score, with the labels written into each file (XMP: title,
   keywords, people, rating) and a `photos.csv` per event. It opens in any file browser and survives without Arthur.
   The index is its own SQLite file, not the organisation's journal: thousands of rows nothing else needs.
2. **Sorting is done on this computer, in a background thread** (`intake.py`, `analyse.py`): date from the camera, then
   the file name, then the file; sharpness, light, colour and detail give a score out of 100 with its reasons. Blurred,
   black, near-identical and screenshot files are set aside for 30 days, never deleted at once. Doubtful ones wait for a
   person. Anything a person touched, starred or used is never demoted.
3. **Photos are never sent to an online AI.** Describing them uses the router's `vision` ability, which only a model on
   the founder's own computer offers (`pc-vision`). Without it, everything above still works.
4. **People are labelled by hand, or by face prints that are off by default.** Turning them on needs `people.manage`;
   turning them off deletes every print. Names are never put on a post or in a prompt.
5. **Faces are blurred on every post unless a permission covers them.** A permission is the existing consent fact, for an
   event or one photo, recorded only with an explicit confirmation. The gate checks it when a draft is sent and
   approved. A post showing faces is tier 3, so no standing approval can pass it. Withdrawing permission, or deleting a
   photo, pulls back everything not yet posted and reports what already was.
6. **The design pack is installed, not committed** (`tools/social_pipeline.py`), into a folder git ignores. Arthur runs it
   as a separate process with a short list of environment variables, so it sees no key. Without it, posts get plain
   covers.
7. **Two ways to design.** House layouts: finished boards in seconds, no AI. The AI designer: the founder's own Claude
   plan, at most `CLAUDE_DESIGN_MAX_PER_DAY` runs, never a paid key. It is shown only heavily blurred stand-ins for
   photos; the real, face-safe photos are put in afterwards on this computer.
8. **The name has one home.** `ORG_NAME` is copied into the pack before every run. Retired names (the pack's list plus
   `ORG_RETIRED_NAMES`) are replaced in every word that enters a draft, and the pack refuses to draw them.
9. **Drafts end at the existing approval desk.** The studio has no way to publish. Approved posts go through the same
   publisher as all others, which makes a job for a person until an account is connected.
10. **One screen module** (`app/dashboard/social-studio.js`) serves the command center and the phone app.

## Consequences

- The library keeps originals until someone deletes them, unlike chat photos, which lose their unblurred originals after
  `MEDIA_RETENTION_DAYS`. That is what a photo drive is for, but it makes the PC's disk the thing to protect and back up.
- The library is only visible to people who may draft posts; volunteers see finished pictures, not the photos.
- The built-in face finder misses some faces. The better model is one command away, and a person can hide a face by hand.
- Video clips are stored and labelled, but posts and reels are made from photos.
