# ADR-0024: Reading pages, and looking things up

Date: 2026-12-25. Status: accepted (built; the founder reviews in the pull request).

## Context

Two gaps from the critique of 25 Dec: Arthur couldn't read a photographed or scanned page, and answered every question
about weather or news with "I can't look that up". Photos never go to an online AI, and nothing may cost money.

## Decision

1. **Pages are read on the computer Arthur runs on**, by RapidOCR (Apache 2.0). Its models come inside the package, so
   nothing is downloaded or asked online. PDFs that hold text are opened with pypdfium2; scanned ones are read as pictures.
2. **An unsure reading says so.** Below 85% certainty the photo goes to the local vision model if one is set up (always as
   PARTICIPANT data, so only a route on our own machine is possible). Without one the text is shown with a warning.
3. **A page is not kept unless asked.** What was just read stays in memory for two hours. "Keep this page as ..." saves its
   text, never the photo, for that person only. The audit records that a page was read, not what it said.
4. **Only the text, and only when asked, can reach an AI**: "notes from this page" treats it as typed notes. A page that
   looks like a list of children or a consent form is refused, because participant data never leaves the computer.
5. **Screens don't speak a page's words.** A browser voice may be an online one. They speak only what comes before the line
   `--- what it says ---`.
6. **Lookups use free public services without a key**: Open-Meteo (weather and air), Google News feeds, Frankfurter (ECB
   exchange rates), Wikipedia. Whole questions are matched by rules, before the departments' commands and without AI.
7. **Only the place, topic, currency or name leaves the computer.** "Look up X" answers from our own records first, and then
   asks nobody. `LIVE_LOOKUPS=0` switches lookups off. They are reads, not outbound actions, so the gate isn't involved,
   as with the opportunity pages Arthur already reads.
8. **No source means "I can't".** Live scores, share prices and traffic have no free source we may use.

## Consequences

- About 100 MB more to install. `pip install -r requirements.txt` (or Install-Arthur) is needed after this update.
- Hindi and handwriting read badly without the local vision model.
- Google's feeds are meant for personal, non-commercial reading. Headlines are shown to the person who asks, never
  republished or used in posts. Frankfurter calls its v1 address deprecated but says that it keeps working.
