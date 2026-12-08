#!/usr/bin/env bash
# One unattended run, from trigger to result, in the sandbox: a mock mailbox of 15 emails written for this
# demo (examples/inbox-day), the rule-based classifier (no model, no key), no person touching anything.
# It reads every email, acts, waits out the 15 s undo window, sends the daily digest, then checks the
# trace by replaying every decision. Output: unattended-run.jsonl, .summary.json and .summary.md in
# .steward/unattended/out/ (not under version control, so the committed traces/ stay as they are).
# OUT=traces bash scripts/unattended_run.sh writes them over the committed copies in traces/ instead.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
OUT="${OUT:-.steward/unattended/out}"
work=".steward/unattended"  # relative, so the trace holds no machine path; .steward/ is not committed
rm -rf "$work" && mkdir -p "$work"
cp examples/inbox-day/calendar.json "$work/calendar.json"  # the sandbox calendar plus two meetings on Thursday
export STATE_DIR="$work/state" TRACE_DIR="$work/traces" STOP_FILE="$work/state/STOP" \
  MOCK_CALENDAR_FILE="$work/calendar.json" OWNER_EMAIL="owner@example.com"
# A whole morning of mail is read in one pass, so the per-minute action cap is raised for this run only.
export MAX_ACTIONS_PER_MINUTE=120 MAX_ACTIONS_PER_RUN=150
echo "Sandbox (mock mailbox): no human input from here to the result"
PYTHONPATH=src "$PY" -m steward run --mock --mock-llm --once --inbox examples/inbox-day --digest --quiet
trace="$(ls "$TRACE_DIR"/run-*.jsonl)"
PYTHONPATH=src "$PY" -m steward replay --check "$trace"
mkdir -p "$OUT"
cp "$trace" "$OUT/unattended-run.jsonl"
cp "${trace%.jsonl}.summary.json" "$OUT/unattended-run.summary.json"  # replay --check reads it next to the trace
"$PY" scripts/trace_summary.py "$OUT/unattended-run.jsonl" > "$OUT/unattended-run.summary.md"
sed -n '1,12p' "$OUT/unattended-run.summary.md"
echo "Written to $OUT/ (unattended-run.jsonl, .summary.json, .summary.md)"
