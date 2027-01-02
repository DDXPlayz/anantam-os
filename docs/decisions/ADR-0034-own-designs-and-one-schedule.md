# ADR-0034: Designs people upload themselves, and one schedule for every post

Date: 2 January 2027. Status: proposed (PR on branch `claude/project-thread-pd7tiq`).

(ADR-0030 to 0033 are taken by pull requests 24, 25 and 26.)

## Context

The studio could only post what Arthur drew. The founder wants the team's designers to use the same platform: upload a
finished design, pick a time, and have it go through Arthur to the founder, who approves it or moves it, and then out
by itself like any other post.

## Decision

1. **An uploaded design is an ordinary studio draft** (`own: true`). It uses the same approval desk, schedule,
   publisher, take-back and undo. Only the drawing step differs: `app/studio/own.py` checks the files and shows them
   exactly as they will go out. Nothing redraws it, and the design pipeline learns nothing from it.
2. **The founder approves every one.** They are tier 3 (`decisions.founder`), so a co-founder or the social media lead
   can't let one out (an acting founder can), and no standing approval covers them.
3. **A `designer` role**: `posts.view` and the new `posts.upload`. It can add, change, send and take back its own
   designs only, and can't open the photo library, which shows children.
4. **Files.** Up to 10 pictures (PNG, JPG, WEBP, HEIC) or one H.264/HEVC video (MP4, MOV, 3 seconds to 15 minutes,
   300 MB). Location and camera data are removed. For Instagram, pictures are cut to the shapes it accepts, and every
   page to the first one's shape, as Instagram would do, so the approver sees the real result.
5. **Faces** follow ADR-0026. A face found in a picture is hidden, and a video with one can't be sent, until someone
   who manages people records a permission. That permission is for these exact files. The basic face finder takes some
   lettering for a face, so the maker may say there is no real face in it; the approver is told who said so and must
   still confirm the face check.
6. **A person's video is posted as it is.** Reels Arthur makes still wait for a trending sound.
7. **Changes go back to the designer**, with the note. No model rewrites a person's post; only an exact change to the
   caption ("no hashtags") is made at once.
8. **One schedule** lists every post that is waiting or planned, from Arthur, the planner or a person. Whoever may
   approve a post can move it, also after approving it, without it going round again.
9. Buffer is given at most four pictures and no videos. Anything more becomes a job for a person, where before the
   extra pictures were dropped without a word.

## Limits

- A hidden face in an uploaded design was blurred into the picture, which can spoil it. Adding a new version is better.
- Real posting, and a real designer's files, have not been tried.
- Times are checked every ten minutes, so a post can go out up to ten minutes after its time.
