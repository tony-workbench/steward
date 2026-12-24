"""TRACE_KEEP_DAYS deletes old run files and nothing else."""

import os
import time

from steward.agent import prune_traces
from steward.config import Settings


def test_old_run_files_go_and_everything_else_stays(tmp_path):
    old, new, other = tmp_path / "run-old.jsonl", tmp_path / "run-new.jsonl", tmp_path / "notes.jsonl"
    for f in (old, new, other, tmp_path / "run-old.summary.json"):
        f.write_text("{}")
    stale = time.time() - 10 * 86400
    for f in (old, other, tmp_path / "run-old.summary.json"):
        os.utime(f, (stale, stale))
    assert prune_traces(Settings(trace_dir=tmp_path, trace_keep_days=0)) == 0 and old.exists()
    assert prune_traces(Settings(trace_dir=tmp_path, trace_keep_days=7)) == 2
    assert not old.exists() and new.exists() and other.exists()
