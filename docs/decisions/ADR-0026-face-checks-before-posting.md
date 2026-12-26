# ADR-0026: "No face found" is not "no face": a person checks before anything is posted

Date: 2026-12-26. Status: proposed (built; the founder reviews in the pull request). Tightens ADR-0012 and the media
rules in `app/media/store.py`.

## Context

Most photos the team sends are of children at sessions. The store blurred the faces it found and treated a photo with
no face found as safe, so the original could be posted. The default finder on the Telegram and WhatsApp path was
OpenCV's Haar cascade, which misses side-on, small and partly covered faces; the better YuNet detector (already used
for face sign-in) ran only on the studio path, and only when both face models were installed. A board drawn in the
studio from consented, unblurred photos was registered as "faces: 0", so the media store treated it as face-safe
whatever happened to the consent later.

## Decision

1. **YuNet on every path.** `app/media/faces.detect_faces` uses YuNet whenever its model file is installed and matches
   `MODELS.sha256` (the face-sign-in models' lock file), with a low score threshold. Haar is only the fallback. While
   photos are being handled without YuNet, the founder gets a daily system note saying so and how to install it.
2. **A face check on the approval card, not a blur of everything.** Every photo the team sends starts as "needs a face
   check", and so does every picture made from photos: brand covers, reels and studio boards. Until an approver checks:
   - the approval card and the dashboard show approvers the version that would be posted (the blurred copy where a
     face was found, never an unblurred face without consent);
   - nothing can publish it: `postable_path` is empty, so the publisher, the public media link, reels and the planner
     can't use it;
   - the card's first button is "Faces checked, approve". A plain "approve" is refused with an explanation and
     nothing changes. The tap records who looked (asset `face_checked_by`, audit `media.faces_checked`) and then runs
     the usual approval (step-up after a face sign-in, gate check with that approver);
   - standing approvals never cover a card whose photos still need the check.
   A class consent that covers social media makes the check unnecessary for that session's photos, because a missed
   face is then a consented one. Text-only announcements need no check. This applies to photos linked to a session and
   to photos linked to none: an unknown origin is never treated as safe.
3. **Studio boards say whose consent they show.** A board drawn from consented, unblurred photos is registered with
   those consent records (`consent_keys`) and a face count. It is served unblurred only while every one of those
   consents covers social media; otherwise it is not served at all. Consent never stands in for a board's face check,
   because a board can mix photos from different sessions.
4. **Existing databases.** Media saved before this change loads as "needs a face check" (except the text-only
   announcements), so posts already waiting for approval ask for the check. An approved post that is not yet published
   and uses such media is posted by a person (the publisher's existing manual fallback) rather than automatically.

## Why this and not more blur

Blurring every skin-coloured or upper region of every photo would make posts useless and still miss cases. The
approval card is already where a person looks at every post before it goes out; making the look explicit for faces
costs one tap and keeps the existing flow.

## Consequences

- One more conscious tap per photo post. Posts with photos can't go out on standing approvals until checked.
- The command center asks for the confirmation in a dialog; the classic dashboard and chat cards show the new button.
- Not covered: a person who taps "Faces checked" without looking. The audit trail says who did.
