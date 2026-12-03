# Working on Anantam OS

1. **Set up:** Python 3.11. Run `python -m venv .venv`, then `.venv\Scripts\pip install -r requirements.txt`.
2. **Try it:** `.venv\Scripts\python -m app.demo`, then open http://127.0.0.1:8000/demo. It needs no accounts or
   keys.
3. **Read first:** `docs/ARCHITECTURE.md`, then `docs/spec/vision.md`, then `CLAUDE.md` (the project rules, which
   apply to people too).
4. **Branch per change:** `git checkout -b your-name/short-topic`. Open a pull request; never push to `main`
   directly.
5. **Tests before every commit:**
   - Run `.venv\Scripts\python -m unittest discover -s tests`. All tests must pass.
   - Run `.venv\Scripts\python -m ruff check app tests tools`. It must be clean.
   - New behaviour needs a test, and tests use synthetic data only.
6. **Never commit secrets.** Keys go in your own `.env`, copied from `.env.example`, which git ignores. If a key
   ever lands in a commit or a chat, revoke it.
7. **Safety rules are not optional:**
   - outbound actions go through the gate, and AI calls go through the router;
   - no paid AI;
   - children's data stays local;
   - people approve.

   See "The rules that must never break" in `docs/ARCHITECTURE.md`. A change that weakens one needs the
   founder's decision, recorded as an ADR in `docs/decisions/`.
8. **Decisions** go in `docs/decisions/ADR-NNNN-topic.md`: what was decided, why, and the consequences.
