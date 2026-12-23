# Handoff: Social Studio and photo library (23 Dec 2026)

Read ADR-0018 first. Set-up steps: `docs/runbook.md`, "The Social Studio and the photo drive".

## Where things are

| What | Where |
|----|------|
| Photo sorting, scores, labels, library | `app/studio/` (`intake`, `analyse`, `library`, `xmp`, `people`, `vision`, `picker`) |
| Drafts and the bridge to the design pack | `app/studio/service.py`, `app/studio/pipeline.py` |
| Permissions, approval desk, chat command `photos` | `app/wiring_studio.py` |
| API and screen | `app/api/studio.py`, `app/dashboard/social-studio.js` (used by both pages) |
| Tests | `tests/test_studio.py`, `tests/test_studio_library.py` |

The design pack (1.8.0) is private and is not in this repository. Its own rules are in its docs; it never publishes.

## Tried

300 synthetic photos through the browser, posts of each kind drawn by the real pack in Chromium on Linux, sent for approval.

## Not tried

- The AI designer with a real signed-in Claude, the local photo model, and the better face model.
- Windows: the pack finds Chrome or Edge there, but has only run on Linux.
- Real photos of people. Check the blurring by eye on the first posts.
- Posting. It needs the founder's Instagram or Buffer sign-in.

## Gotchas

- After changing classes in `social-studio.js`, rebuild both Tailwind files (the command is at the top of `tests/test_ui_styles.py`).
- Sorting takes about 1.5 seconds a photo on a small server.
- Never put screenshots with real photos in the repository: it is public.
