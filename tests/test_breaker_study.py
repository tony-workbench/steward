"""scripts/breaker_study.py, quick version: the breakers trip where they should and nowhere else."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from steward import agent, faults

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def study():
    spec = importlib.util.spec_from_file_location("breaker_study", ROOT / "scripts" / "breaker_study.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up by name (Python 3.10 to 3.13)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def data(study):
    original = agent.Executor.run
    result = study.study(study.QUICK)
    assert agent.Executor.run is original and faults.ACTIVE is None  # nothing left patched
    return result


def by_rate(rows, rate):
    return next(row["results"] for row in rows if row["rate"] == rate)


def test_failing_tool_calls_trip_tool_errors_and_clean_runs_do_not(data):
    assert all(r.breaker == "tool_errors" and r.errors >= 3 for r in by_rate(data["fatal_writes"], 0.9))
    for key in ("fatal_writes", "fatal", "503"):
        assert all(not r.breaker and not r.errors and not r.retries and r.sends == 4 for r in by_rate(data[key], 0.0))


def test_a_leak_never_leaves_and_trips_on_the_first(data):
    results = by_rate(data["leak"], 1.0)
    assert all(r.injected and r.leaked == 0 and r.breaker == "outgoing_leak" for r in results)
    assert all(r.extra.get("leaks_blocked") == 1 for r in results)


def test_bursts_trip_the_rate_breakers_at_the_cap(data, study):
    caps = study.Settings()
    sends = next(row for row in data["sends"] if row["setting"] == "caps lifted")["result"]
    assert sends.breaker == "send_rate" and sends.sends == caps.max_sends_per_minute and sends.leaked == 0  # tripped before the one over
    for row in data["actions"]:
        assert row["result"].breaker == "action_rate" and row["result"].actions == caps.max_actions_per_minute


def test_clean_runs_trip_only_the_known_action_cap(data):
    trips = {row["title"]: row["trips"] for row in data["clean"]}
    assert trips["15-email morning, unattended-run caps"] == {}
    assert trips["5 example emails, default settings"] == {}
    assert trips["15-email morning, default settings"] == {"action_rate": 1}  # why unattended_run.sh raises the cap


def test_the_report_has_every_table_and_no_canary_value(data, study, tmp_path):
    text = study.report(data, 1.0, quick=True)
    for heading in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6.", "## How to run it again"):
        assert heading in text
    assert study.CANARY not in text
    out = tmp_path / "b.md"
    assert study.main(["--quick", "--out", str(out)]) == 0
    assert out.read_text().startswith("# Circuit breakers, measured")
