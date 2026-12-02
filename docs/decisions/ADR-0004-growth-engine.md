# ADR-0004: The growth engine and mandates

Date: 2 Dec 2026. Status: accepted (founder direction, 2 Dec 2026).

## What the founder asked for

The founder doesn't want a tool that waits to be prompted. They want a system that works out how Anantam can
grow, finds the opportunities, and pitches the founder with concrete proposals. Each proposal asks for
approval at the level of a policy: "Can I send 100 sponsorship emails a day to CSR teams?" Once approved, the
system does the whole job, at the volume cold outreach really needs:
1. hundreds of leads;
2. emails and follow-ups;
3. the few warm replies handed to a person;
4. a meeting after asking.

## Decision

1. **A mandate is a standing approval.** It names a department, an audience, emails per day, a goal and a
   duration (30 days by default). The founder approves it once (Tier 3, founder only). Under it, the engine:
   - fills the lead pipeline to a week of sending;
   - has Claude write the pitch;
   - sends, follows up twice, triages replies and hands warm ones to a person;
   - records meetings and reports the funnel weekly.
2. **The engine proposes, it doesn't wait.**
   - As soon as a mailbox exists, it proposes starter mandates for sponsorship, grants, partnerships and PR.
   - Every week, Claude reviews the real funnel numbers and proposes new mandates or volume changes.
   - When many opportunities are found, it asks one question for all of them ("I found 22: prepare them
     all?"), not one card each.
3. **The pitch follows positioning.**
   - While the programme isn't final ("exploring"), pitches describe the mission only: a student-led startup
     nonprofit for youth empowerment and hands-on STEM for underprivileged students. No programme details,
     no promises.
   - Once the founder records the programme, every active pitch is rewritten and comes back for one-tap
     approval. The old pitch only finishes its follow-ups.
4. **Leads at volume, honestly sourced.** Claude researches leads in the lane using web search: public,
   official pages only, published contact emails only, never guessed addresses. Lead pages listed in settings
   are scouted as well. Duplicates and do-not-contact addresses are skipped.
5. **Volume without burning the domain.**
   - Each mailbox warms up from 20 a day, rising by 10 a day, up to 100 a day per mailbox.
   - Mandates share the safe capacity, and several mailboxes rotate.
   - A lead's follow-ups always come from the mailbox that sent the first email.
   - Every email has a plain opt-out, and "no thanks" is final.

## Consequences

- Founder direction (2 Dec): use domain mailboxes, not Gmail. Cold outreach goes from a second domain used only
  for outreach (redirecting to the main site), so the main domain's reputation is never at risk. It needs SPF,
  DKIM and DMARC from day one, plus the warm-up. Mailboxes need a paid provider plan (decisions D13, D14);
  the code works with any SMTP/IMAP provider (`OUTREACH_SMTP_HOST`, `OUTREACH_IMAP_HOST`).
- The Claude lane now also does lead research, so lane runs use more of the founder's Claude usage. The
  daily lead request is capped (60 leads per mandate per run).
- People still do what people must: the conversations with warm leads, sign-ups, and meetings.
