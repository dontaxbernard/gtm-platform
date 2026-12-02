#!/usr/bin/env bash
# Daily job-hunt run: fetch boards, then the lead recruiter runs the ten hunters and writes the Breakdown.
# Does nothing until `python -m jobhunt.hunt go` has created $JOBHUNT_HOME/GO.
#
#   JOBHUNT_HOME=~/job-hunt ./jobhunt/run_daily.sh
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export JOBHUNT_HOME="${JOBHUNT_HOME:-$REPO/jobhunt/private}"
TODAY="$(date +%F)"
LOG_DIR="$JOBHUNT_HOME/logs"

if [[ ! -f "$JOBHUNT_HOME/GO" ]]; then
  echo "$(date -Iseconds) paused: no GO file in $JOBHUNT_HOME, nothing run."
  exit 0
fi
mkdir -p "$LOG_DIR"
cd "$REPO"
python3 -m jobhunt.hunt fetch || echo "fetch failed; hunters will note it" >&2

cd "$REPO/jobhunt"
claude -p "Today is $TODAY. JOBHUNT_HOME is $JOBHUNT_HOME. Run the daily hunt exactly as CLAUDE.md describes." \
  --add-dir "$JOBHUNT_HOME" \
  --permission-mode acceptEdits \
  --output-format text \
  2>&1 | tee "$LOG_DIR/$TODAY.log"
