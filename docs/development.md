# Development

## Layout

```text
src/steward/      the agent, the server and the pages (ui/); every module is listed in AGENT.md, Files
demo/             the video and its narration
docs/             the demo site (docs/demo/), the approval demo's transcript, the learning curve, the score history
exams/            the eleven test sets with their answers and recorded Gemini answers (v1 to v5, v10 to v15), owner address a placeholder
examples/         inbox/ and calendar.json (five example emails and a calendar for mock mode); inbox-day/ (the 15 emails of the
                  unattended run); ask-owner/ (the question demo)
scripts/          verify.py (checks every claim in README.md and START_HERE.md); unattended_run.sh (one unattended run and its replay check); sample_traces.sh (records the sample traces);
                  trace_summary.py (a trace's summary); export_demo_site.py (the demo site's data); breaker_study.py
                  (measures the circuit breakers); run_hostile_set.py (runs a hostile set); live_vs_exam.py (a live run
                  against the exam, verdict by verdict); learning_check.py (a learned classifier against the rules)
tests/            pytest suite (tests/ui/: the demo played on the page's own script), red-team, stand-in and chaos results, breaker measurements, red-team traces
traces/           recorded sample runs
START_HERE.md     what to check, the command for each, the stop numbers
AGENT.md          architecture, tools, permissions, models
SAFETY.md         guardrails, kill switch, monitoring, audit trail
BACKEND.md        the service: worker, database, REST API, the monitor's screens
THIRD_PARTY_NOTICES.md  the MIT licence of the dashboard the monitor's layout follows
```

## Contributing

Issues are welcome. The [licence](../LICENSE) does not allow changed copies, so pull requests from outside are not taken. The owner's own changes to the signals, the policy or the guard each come with a test.

### Development setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"
cp .env.example .env
```

### Running tests

```bash
python -m pytest -q
python scripts/verify.py   # the tests, then every claim checked; ends with ALL CHECKS PASSED (N)
```

The suite needs no account, key or network. `tests/test_no_secrets_in_tree.py` scans every tracked file for keys, tokens, private keys, home folders and addresses outside the example domains; `tests/test_readme_numbers.py` checks the numbers in the README and these docs against the files they come from (the unattended trace, a rules-mode run on `exams/`, the breakers in the code). `PYTHONPATH=src python scripts/breaker_study.py` measures the circuit breakers (under a minute) and writes [tests/chaos/BREAKERS.md](../tests/chaos/BREAKERS.md). `tests/test_week_page.py` also runs the page's own script through the whole demo under Node (18 or later) and is skipped when Node is not installed.
