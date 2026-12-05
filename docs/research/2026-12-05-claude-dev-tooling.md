# Claude Code dev tooling: sources checked (5 Dec 2026)

| Wanted | Real source | Licence | Notes |
| --- | --- | --- | --- |
| Graphify | https://github.com/Graphify-Labs/graphify (v0.9.126), PyPI `graphifyy` (double y; other `graphify*` packages are unaffiliated) | Apache-2.0 | Code is parsed locally with tree-sitter. Docs and images use the assistant's model. No telemetry by default; the CLI prints a Graphify Cloud link after builds. |
| Superpowers, Systematic Debugging, TDD, Subagent-Driven Development, Code Review, Verification Before Completion, Git Worktrees | https://github.com/obra/superpowers (v7.0.2, commit 22f0b46), as `superpowers@claude-plugins-official` | MIT | One plugin holds all of these skills. SessionStart hook injects `using-superpowers` (~3 KB). The brainstorming visual server loads a logo from primeradiant.com. |
| Frontend Design | https://github.com/anthropics/claude-plugins-official `plugins/frontend-design` (also in anthropics/skills) | Apache-2.0 | Skill only, no hooks or scripts. |
| Code Review (command) | https://github.com/anthropics/claude-plugins-official `plugins/code-review` | see repo | `/code-review` for PRs; posts comments only with `--comment`. Claude Code also has a built-in code review. |

See ADR-0008 for what was installed and why.
