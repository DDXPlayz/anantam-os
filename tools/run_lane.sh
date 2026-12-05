#!/usr/bin/env bash
# Runs the Claude lane once on the server: the founder's own Claude Code does up to LANE_MAX_JOBS queued jobs.
# Allowed under the plan's terms when the founder signed in on this server through `claude login` (see
# docs/research/2026-12-05-claude-lane-on-server.md). It shares the plan's limits with the founder's own use.
#
# One-time setup, as the user that runs the lane (never root, never with ANTHROPIC_API_KEY set):
#   claude login
#   claude mcp add anantam-lane -e AOS_URL=http://127.0.0.1:8000 -e LANE_TOKEN=<token> -- python3 <repo>/tools/claude_lane_mcp.py
# Then two cron lines (crontab -e), times in the server's zone:
#   40 7 * * *  <repo>/tools/run_lane.sh
#   50 21 * * * <repo>/tools/run_lane.sh
set -euo pipefail
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN
max="${LANE_MAX_JOBS:-8}"
log="$(dirname "$0")/../data/lane.log"
mkdir -p "$(dirname "$log")"
prompt="Process at most ${max} Anantam lane jobs, then stop. Repeat: call anantam_next_job; if it says \"no jobs\", stop.
Otherwise do exactly what the job's instructions say, using only its context, and send the finished text with
anantam_submit_result. Never invent facts or numbers. Keep each answer in the exact format the job asks for.
For research jobs, use web search and only public, official pages. Never guess an email address."
echo "$(date -Is) lane run started (max ${max})" >> "$log"
claude -p "$prompt" --allowedTools "mcp__anantam-lane__anantam_next_job,mcp__anantam-lane__anantam_submit_result,WebSearch,WebFetch" >> "$log" 2>&1 || echo "$(date -Is) lane run failed: $?" >> "$log"
echo "$(date -Is) lane run finished" >> "$log"
