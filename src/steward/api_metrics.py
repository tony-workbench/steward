"""The counters of `GET /api/v1/metrics`, in the Prometheus text format."""

from __future__ import annotations


def _label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def metrics(totals: dict, worker: dict | None, stopped: bool) -> str:
    """Prometheus text format, version 0.0.4."""
    lines: list[str] = []

    def metric(name: str, kind: str, help_text: str, samples: list[tuple[dict, float]]) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            tag = ",".join(f'{k}="{_label(v)}"' for k, v in labels.items())
            lines.append(f"{name}{{{tag}}} {value}" if tag else f"{name} {value}")

    metric("steward_runs_total", "counter", "Runs by outcome.",
           [({"status": k}, v) for k, v in sorted(totals["runs_by_status"].items())] or [({}, 0)])
    metric("steward_emails_total", "counter", "Emails handled.", [({}, totals["emails"])])
    metric("steward_actions_total", "counter", "Tool results by tool and status.",
           [({"tool": k.split(":")[0], "status": k.split(":")[1]}, v) for k, v in sorted(totals["actions_by_tool"].items())]
           or [({}, 0)])
    metric("steward_guard_blocks_total", "counter", "Steps the guard refused, by rule.",
           [({"rule": k}, v) for k, v in sorted(totals["blocks_by_rule"].items())] or [({}, 0)])
    metric("steward_llm_cost_usd_total", "counter", "Model cost in US dollars.", [({}, totals["cost_usd"])])
    metric("steward_llm_tokens_total", "counter", "Model tokens.",
           [({"direction": "in"}, totals["tokens_in"]), ({"direction": "out"}, totals["tokens_out"])])
    metric("steward_trace_chain_failures", "gauge", "Finished runs whose hash chain does not verify.",
           [({}, totals["chain_failed"])])
    metric("steward_outbox_queued", "gauge", "Sends waiting out the undo window.", [({}, totals["queued"])])
    metric("steward_questions_open", "gauge", "Questions to the owner still open.", [({}, totals["questions_open"])])
    metric("steward_negotiations", "gauge", "Negotiations by state.",
           [({"state": k}, v) for k, v in sorted(totals["negotiations_by_state"].items())] or [({}, 0)])
    metric("steward_kill_switch_engaged", "gauge", "1 while the kill switch is on.", [({}, int(stopped))])
    if worker:
        metric("steward_worker_consecutive_failures", "gauge", "Failed runs in a row.",
               [({}, worker["consecutive_failures"])])
        metric("steward_worker_uptime_seconds", "gauge", "Seconds since serve started.", [({}, worker["uptime_s"])])
    return "\n".join(lines) + "\n"
