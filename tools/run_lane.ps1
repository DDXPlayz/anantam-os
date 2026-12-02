# Runs the Claude lane once: your own Claude Code processes every queued Anantam job, then exits.
# Uses your Claude subscription on your PC; nothing about your Claude login goes to the server.
#
# One-time setup (with Claude, about 10 minutes):
#   1. Add the connector to Claude Code (AOS_URL and LANE_TOKEN come from the server's secret file):
#        claude mcp add anantam-lane -e AOS_URL=https://<server> -e LANE_TOKEN=<token> -- python <path>\tools\claude_lane_mcp.py
#   2. Schedule this script twice a day (07:40 and 21:50) in Windows Task Scheduler:
#        schtasks /Create /TN "Anantam lane" /SC DAILY /ST 07:40 /TR "powershell -NoProfile -File <path>\tools\run_lane.ps1"
#        schtasks /Create /TN "Anantam lane evening" /SC DAILY /ST 21:50 /TR "powershell -NoProfile -File <path>\tools\run_lane.ps1"
$ErrorActionPreference = "Stop"
$log = Join-Path $PSScriptRoot "..\data\lane.log"
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
$prompt = @'
Process all Anantam lane jobs. Repeat: call anantam_next_job; if it says "no jobs", stop. Otherwise do exactly what
the job's instructions say, using only its context, and send the finished text with anantam_submit_result.
Never invent facts or numbers. Keep each answer in the exact format the job asks for.
For research jobs, use web search and only public, official pages. Never guess an email address.
'@
"$(Get-Date -Format s) lane run started" | Add-Content $log
claude -p $prompt --allowedTools "mcp__anantam-lane__anantam_next_job,mcp__anantam-lane__anantam_submit_result,WebSearch,WebFetch" 2>&1 |
    Add-Content $log
"$(Get-Date -Format s) lane run finished" | Add-Content $log
