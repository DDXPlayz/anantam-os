# ADR-0001: Adopt the Final Architecture

- Status: accepted
- Date: 2026-12-01
- Decider: founder

## Decision

Build Anantam OS as specified in "Anantam OS — Final Architecture and Build Plan"
(https://claude.ai/artifact/C5gUmewUo2vy7g8b7SnHMd), with the V2.2 Blueprint as the detailed specification.

## Consequences

- Week 1 core is built in this repository with the Python standard library first, so it is testable
  before any package is installed or account created.
- Brand values (domain, X handle, Instagram name, PA name) are settings, not constants: the team has not
  decided them yet.
- Installing third-party packages needs the founder's explicit go-ahead (asked in the morning brief).

## Open items carried

Question Log Q2 (domain, handles: pending team branding discussion), Q4–Q15; Issue Log items needing tests
or decisions (12, 15, 24, 25, 27).
