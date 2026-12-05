# ADR-0013: Claude Code dev tooling (Graphify, Superpowers, Anthropic plugins)

Date: 5 Dec 2026. Status: accepted (the founder asked for it).

## Decision

- **Graphify** (Graphify-Labs/graphify, Apache-2.0, PyPI `graphifyy`) is installed project-scoped with
  `graphify install --project`: the skill in `.claude/skills/graphify/`, its PreToolUse hooks (Bash|Grep,
  Read|Glob) and a SessionStart (compact) hook in `.claude/settings.json`, and a section in `CLAUDE.md`.
  Strict mode is off. `graphify-out/` is gitignored and built locally. No API-key backend or `anthropic`
  extra, since this repo never sets `ANTHROPIC_API_KEY`.
- `.claude/settings.json` enables three plugins from Anthropic's official marketplace
  (`claude-plugins-official`): `superpowers` (obra/superpowers, MIT, pinned by the marketplace to a commit),
  `frontend-design` and `code-review`.

## Consequences

- Each developer machine (and any cloud environment) needs the CLI: `uv tool install graphifyy`. Without it
  the hooks fail with a non-blocking "command not found" and Claude carries on.
- Superpowers' SessionStart hook adds about 3 KB of instructions to every session.
- Superpowers' subagent-driven-development skill does not override the CLAUDE.md rule "no subagents unless
  the task truly needs parallel research"; CLAUDE.md wins.
- `code-review` posts GitHub comments only when called with `--comment`; humans still merge.
- Remove: `graphify uninstall --project`, and delete the `enabledPlugins` entries.
