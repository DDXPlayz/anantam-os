#!/bin/bash
# Double-click to install or update the Arthur desktop app on a Mac (ADR-0030). Safe to run again.
cd "$(dirname "$0")" || exit 1
bash ./setup-arthur-mac.sh "$@"
status=$?
echo
read -r -p "Press Return to close this window. " _
exit $status
