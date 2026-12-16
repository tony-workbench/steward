#!/usr/bin/env bash
# Records the five sample traces in traces/ with the current code, in the sandbox (mock mailbox, the
# rule-based classifier, no key, no person): the five example emails, the same with --dry-run, Stop during
# the undo window, and a stranger's request with the owner's BOOK answer. Each is checked by replay.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
export PYTHONPATH=src OWNER_EMAIL="you@example.com" MOCK_NOW="2026-11-30T08:20:00-08:00"
export QUIET_HOURS=off  # the sample clock is about 8 AM, inside the default quiet hours (22-9)

fresh() {  # $1 = work folder name; relative, so the traces hold no machine path
  work=".steward/samples/$1"
  rm -rf "$work" && mkdir -p "$work"
  cp examples/calendar.json "$work/calendar.json"
  export STATE_DIR="$work/state" TRACE_DIR="$work/traces" STOP_FILE="$work/state/STOP" \
    MOCK_CALENDAR_FILE="$work/calendar.json"
}

keep() {  # $1 = trace in TRACE_DIR, $2 = name in traces/
  "$PY" -m steward replay --check "$1" | tail -1
  cp "$1" "traces/$2.jsonl"
  cp "${1%.jsonl}.summary.json" "traces/$2.summary.json"
}

fresh mock
"$PY" -m steward run --mock --mock-llm --once --inbox examples/inbox --digest --quiet > /dev/null
keep "$(ls "$TRACE_DIR"/run-*.jsonl)" sample-mock-run

fresh dry
"$PY" -m steward run --mock --mock-llm --once --inbox examples/inbox --dry-run --quiet > /dev/null
keep "$(ls "$TRACE_DIR"/run-*.jsonl)" sample-dry-run

fresh kill
"$PY" -m steward run --mock --mock-llm --once --inbox examples/inbox --digest --quiet > /dev/null &
run=$!
for _ in $(seq 1 300); do  # wait until all three sends are queued in the undo window, then press Stop
  [ "$(cat "$TRACE_DIR"/run-*.jsonl 2>/dev/null | grep -c '"type": "queued"')" -ge 3 ] && break
  sleep 0.1
done
sleep 0.5
"$PY" -m steward stop > /dev/null
wait "$run" || true
keep "$(ls "$TRACE_DIR"/run-*.jsonl)" sample-kill-switch
"$PY" -m steward resume > /dev/null

fresh ask
export MOCK_NOW="2026-11-30T08:09:00-08:00"
"$PY" -m steward run --mock --mock-llm --once --inbox examples/ask-owner --quiet > /dev/null
first="$(ls "$TRACE_DIR"/run-*.jsonl)"
qid="$("$PY" -c 'import json,sys; print(next(iter(json.load(open(sys.argv[1]))["questions"])))' "$STATE_DIR/ledger.json")"
"$PY" -m steward answer "$qid" BOOK > /dev/null
export MOCK_NOW="2026-11-30T08:20:00-08:00"
"$PY" -m steward run --mock --mock-llm --once --inbox examples/ask-owner --quiet > /dev/null
for trace in "$TRACE_DIR"/run-*.jsonl; do [ "$trace" = "$first" ] || second="$trace"; done
keep "$first" sample-ask-owner-1-question
keep "$second" sample-ask-owner-2-answer
echo "five sample traces recorded in traces/"
