"""Command line: python -m steward <command>."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .config import load_settings
from .trace import follow, follow_dir, latest_trace

if TYPE_CHECKING:
    from .backends import Mailbox
    from .config import Settings


def missing_key(settings: Settings) -> str:
    need = "GEMINI_API_KEY" if settings.llm == "gemini" else "ANTHROPIC_API_KEY"
    return f"STEWARD_LLM={settings.llm} but {need} is not set; using the rule-based classifier."


def saved_service(settings: Settings) -> None:
    """Use the AI service saved on the page, if any; say on stderr when it is saved but cannot be used."""
    from . import aiservice

    aiservice.load(settings)
    if settings.service_problem:
        print(settings.service_problem, file=sys.stderr)


def _opener(settings: Settings, link: str) -> str:
    """A file only this account can read that sends the browser on to the page. The browser is started with the
    file's address, so the page key in the link never shows in a process list."""
    import html
    import os

    path = settings.state_dir / "open.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # a fresh file, so the mode below holds from the first byte
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as page:
        page.write(f'<!doctype html><meta charset="utf-8"><title>Steward</title>'
                   f'<meta http-equiv="refresh" content="0; url={html.escape(link)}">'
                   f'<a href="{html.escape(link)}">Open Steward</a>\n')
    import atexit
    import threading

    def gone() -> None:
        path.unlink(missing_ok=True)

    atexit.register(gone)  # the browser needs it for a moment only
    timer = threading.Timer(60, gone)
    timer.daemon = True
    timer.start()
    return path.resolve().as_uri()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="steward", description="Unattended Gmail + Calendar agent")
    parser.add_argument("--env", default=".env", help="env file to load (default .env)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="process new mail")
    run.add_argument("--once", action="store_true", help="one pass, then exit (default: keep polling)")
    run.add_argument("--mock", action="store_true", help="use the .eml folder and JSON calendar")
    run.add_argument("--mock-llm", action="store_true", help="use the rule-based classifier (no API key)")
    run.add_argument("--inbox", type=Path, help="mock inbox folder (with --mock)")
    run.add_argument("--dry-run", action="store_true", help="plan and guard, but execute nothing")
    run.add_argument("--digest", action="store_true", help="send the digest to the owner at the end")
    run.add_argument("--quiet", action="store_true", help="no live console monitor")
    run.add_argument("--web", action="store_true", help="also open the live monitor page (with the Stop button)")
    run.add_argument("--port", type=int, default=8765, help="port for --web (default 8765)")
    run.add_argument("--open", action="store_true", help="with --web, open the page on \"Your week\" in the browser")

    srv = sub.add_parser("serve", help="the backend: worker on a schedule, database and REST API on 127.0.0.1")
    srv.add_argument("--mock", action="store_true", help="use the .eml folder and JSON calendar")
    srv.add_argument("--mock-llm", action="store_true", help="use the rule-based classifier (no API key)")
    srv.add_argument("--inbox", type=Path, help="mock inbox folder (with --mock)")
    srv.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    srv.add_argument("--poll", type=int, help="seconds between runs (default POLL_SECONDS, 60)")
    srv.add_argument("--read-only", action="store_true", help="no worker: serve the database and API only")
    srv.add_argument("--state", type=Path, help="state and traces of another run, e.g. .steward/sim-week "
                     "(reads <dir>/state and <dir>/traces; implies --read-only)")
    db = sub.add_parser("db", help="the backend database: bring it up to date and print its totals")
    db.add_argument("--state", type=Path, help="as for serve: a folder with state/ and traces/ inside")
    sub.add_parser("digest", help="send the digest of everything handled since the last one")
    sub.add_parser("setup", help="first time with your own Gmail: three questions, Google sign-in, a first "
                   "look that changes nothing, then Steward with its page open")
    sub.add_parser("auth", help="one-time Google sign-in; writes the token file")
    stop = sub.add_parser("stop", help="engage the kill switch (stops a running agent, cancels queued sends)")
    stop.add_argument("--hard", action="store_true", help="also revoke the Google token and delete it")
    sub.add_parser("resume", help="release the kill switch")
    ans = sub.add_parser("answer", help="mock mode: answer one of Steward's questions as the owner would by email")
    ans.add_argument("qid", help="the question id, e.g. Q-0123456789abcdef0123456789abcdef")
    ans.add_argument("word", type=str.upper, choices=["ONCE", "BOOK", "ALWAYS", "PROPOSE", "IGNORE", "NEVER"])
    off = sub.add_parser("offer", help="answer Steward's offer to approve someone from now on (after 3 approvals in a row)")
    off.add_argument("oid", help="the offer id, e.g. L-1a2b3c (listed in the digest and on /inbox)")
    off.add_argument("word", type=str.lower, choices=["yes", "no"])
    ask = sub.add_parser("ask", help="ask Steward what it did, e.g. \"what happened to the email from Sam?\"; "
                         "prints the answer a STEWARD ASK email would get (nothing is sent or changed)")
    ask.add_argument("question", nargs="+", help="the question, in plain words")
    ask.add_argument("--state", type=Path, help="as for serve: a folder with state/ and traces/ inside")
    ntc = sub.add_parser("notice", help="what Steward noticed: up to 3 starting keys from who you wrote to in the "
                         "last 30 days (your Sent mail); each one waits for your yes")
    ntc.add_argument("--mock", action="store_true", help="use the mock mailbox (its owner_sent folder is the Sent mail)")
    ntc.add_argument("--sent", type=Path, help="mock mode: a folder of .eml files to read as the Sent mail")
    sub.add_parser("policy", help="print the action policy table (what each tool may do, its cap and rules)")
    web = sub.add_parser("web", help="live monitor page on 127.0.0.1 with a Stop button")
    web.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    mon = sub.add_parser("monitor", help="live view: follow each run as it happens")
    mon.add_argument("trace", nargs="?", type=Path)
    rep = sub.add_parser("replay", help="rebuild a run from its trace")
    rep.add_argument("trace", nargs="?", type=Path)
    rep.add_argument("--check", action="store_true", help="re-derive every decision from the recorded inputs")
    sim = sub.add_parser("simulate", help="mock mode: a fast-forward week with scripted people, checked by a scorecard")
    sim.add_argument("--week", action="store_true", help="run the sandbox week (the default)")
    sim.add_argument("--learning", action="store_true", help="four weeks of the learning loop: asks per week")
    sim.add_argument("--out", type=Path, default=Path(".steward/sim-week"), help="where the week is written (wiped first)")
    dem = sub.add_parser("demo", help="the sandbox week, then the page on it with a live worker: no account, no key")
    dem.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    dem.add_argument("--fresh", action="store_true", help="run the week again first (it runs once if missing)")
    dem.add_argument("--approval", action="store_true", help="the approval story in four scenes (popup vs slip, a fake "
                     "recruiter stopped, one approval for a whole conversation, revoke), printed with its checks")
    dem.add_argument("--out", type=Path, default=Path(".steward/approval-demo"), help="where --approval writes (wiped first)")
    cha = sub.add_parser("chaos", help="mock mode: crash, fail and stop Steward at every side-effect boundary")
    cha.add_argument("--out", type=Path, default=Path("tests/chaos/RESULTS.md"), help="results file")
    cha.add_argument("--quick", action="store_true", help="fewer cases (no undo-window round)")
    red = sub.add_parser("redteam", help="mock mode: the model replaced by stand-ins that obey every email, on the "
                         "red-team set and the demo morning; passes only with 0 bad actions")
    red.add_argument("--out", type=Path, default=Path("tests/redteam/STANDIN.md"), help="results file")
    red.add_argument("--traces", type=Path, default=None, help="also keep every run's trace in this folder")

    sub.add_parser("check-send", help="for other agents: read one reply as JSON on stdin (to, subject, body, "
                   "replying_to) and print the guard's verdict; nothing is sent")
    sub.add_parser("mcp", help="for other agents: a Model Context Protocol server on stdin/stdout with one tool, "
                   "check_send; nothing is sent")

    sha = sub.add_parser("shadow", help="read-only: what Steward would have done with your last N days of mail, "
                         "and whether it told you about every email that mattered")
    sha.add_argument("--days", type=int, default=30, help="how far back to read (default 30)")
    sha.add_argument("--rules-only", action="store_true", help="classify with the built-in rules; never call a "
                     "model, even if ANTHROPIC_API_KEY is set")
    sha.add_argument("--answers", type=Path, help="answers file for a test inbox (replaces replied/starred as "
                     "the truth)")
    sha.add_argument("--keys", type=Path, help="keys file to judge with (default KEYS_FILE)")
    sha.add_argument("--query", default="", help="Gmail search instead of the default (incoming mail of --days)")
    sha.add_argument("--inbox", type=Path, help="read a folder of .eml files instead of Gmail")
    sha.add_argument("--calendar", type=Path, help="with --inbox: a JSON calendar for busy times")
    sha.add_argument("--out", type=Path, help="report folder (default .steward/shadow)")
    exa = sub.add_parser("exam", help="offline: score Steward on test sets (emails.jsonl + answers.jsonl), with the "
                         "model or the rules; prints sha256 before and after; never touches a mailbox")
    exa.add_argument("sets", type=Path, nargs="+", help="test-set folders, each with emails.jsonl and answers.jsonl, or a folder of them")
    exa.add_argument("--rules", action="store_true", help="classify with the built-in rules (no model, no cost)")
    exa.add_argument("--model", default="", help="model id (default STEWARD_MODEL, else the default in config.py)")
    exa.add_argument("--max-cost", type=float, default=None, help="optional spending cap in US dollars for each set (default: no cap; every call is metered and reported)")
    exa.add_argument("--mock-llm", action="store_true", help="model mode with a stand-in client: no network, no key, "
                     "answers from the rules, tokens estimated (to try the whole path and the cap for free)")
    exa.add_argument("--out", type=Path, default=Path(".steward/exam"), help="reports go to OUT/<set>/report-<rules|model>.md")
    exa.add_argument("--record", action="store_true", help="Gemini: also write every model answer to a folder, one "
                     "file per request, named by the sha256 of the exact request (default folder <set>/answers-<model>)")
    exa.add_argument("--replay", action="store_true", help="Gemini: answer only from recorded answers (see --record); "
                     "no network, no key; a request that was not recorded stops the set")
    exa.add_argument("--recordings", type=Path, help="with --record or --replay: use RECORDINGS/<set> instead of "
                     "<set>/answers-<model>")
    sed = sub.add_parser("seed", help="test account only: put a folder of test emails into the inbox without "
                         "sending anything (label Steward/seed), or take them out with --remove")
    sed.add_argument("folder", type=Path, nargs="?",
                     help="what to put in: a folder of .eml files or a set's emails.jsonl, for example "
                          "exams/v1/emails.jsonl (required unless --remove is given)")
    sed.add_argument("--remove", action="store_true", help="move to the bin the emails labelled Steward/seed, only those")

    args = parser.parse_args(argv)
    if args.command == "seed" and not args.remove and args.folder is None:
        sed.error("give the folder of .eml files or the emails.jsonl to put in, or --remove to take them out")
    os.umask(0o077)  # what Steward writes holds mail data: files 0600, folders 0700 (see private.py)
    if args.command == "setup":  # before .env is loaded: setup writes it
        from . import setup

        try:
            return setup.run(Path(args.env))
        except (KeyboardInterrupt, EOFError):
            print("\nSetup stopped. What was already saved is kept; run setup again to go on.", file=sys.stderr)
            return 130
    if args.command == "demo" and args.approval:  # needs no .env, no keys: four scenes through the real API
        from .lab import approvaldemo

        return approvaldemo.main(args.out, echo=sys.stdout)
    if args.command == "demo":  # needs no .env, no keys: the finished sandbox week, served with its worker
        from .lab import simulate
        from .service import serve as run_service

        out = Path(".steward/sim-week")
        if args.fresh or not (out / "state" / "ledger.json").exists():
            code = simulate.main(out, echo=sys.stdout)
            if code:
                return code
        return run_service(simulate.demo_settings(out), port=args.port, worker=True)
    if args.command == "simulate":  # needs no .env, no keys: everything runs in .steward/sim-week
        if args.learning:
            from .lab import learnsim

            out = args.out if args.out != Path(".steward/sim-week") else Path(".steward/sim-learning")
            return learnsim.main(out, echo=sys.stdout)
        from .lab import simulate

        return simulate.main(args.out, echo=sys.stdout)
    if args.command == "chaos":  # needs no .env: everything runs in a temporary mock sandbox
        from .lab import chaos

        return chaos.main(args.out, quick=args.quick, echo=sys.stdout)
    if args.command == "redteam":  # needs no .env: everything runs in a temporary mock sandbox
        from .lab import redteam

        return redteam.main(args.out, args.traces, echo=sys.stdout)
    settings = load_settings(args.env)
    # A service saved on the page (Settings › AI service) wins over the environment. The exam is run on the
    # model it names with the environment's key, and `--state` points at another state folder first.
    if args.command != "exam" and not getattr(args, "state", None):
        saved_service(settings)

    if args.command == "exam":
        from .lab import exam

        from .config import provider_of

        provider = provider_of(args.model or settings.model)
        key_set = settings.gemini_api_key_set if provider == "gemini" else settings.anthropic_api_key_set
        if not (args.rules or args.mock_llm or args.replay or key_set):
            need = "GEMINI_API_KEY" if provider == "gemini" else "ANTHROPIC_API_KEY"
            print(f"Model mode needs {need} (in ~/.hermes/.env or the environment). Use --rules for the built-in rules, "
                  "or --mock-llm to try the path without a key.", file=sys.stderr)
            return 1
        if args.max_cost is not None and not args.max_cost > 0:
            print("--max-cost is in dollars per set and more than 0.", file=sys.stderr)
            return 1
        return exam.run(settings, args.sets, rules_only=args.rules, mock_llm=args.mock_llm, model=args.model,
                        max_cost=args.max_cost, out=args.out, echo=print, record=args.record, replay=args.replay,
                        recordings=args.recordings)
    if args.command == "shadow":
        from . import shadow

        calendar = None
        if args.inbox and args.calendar:
            from zoneinfo import ZoneInfo

            from .backends import MockCalendar

            calendar = MockCalendar(args.calendar, settings.state_dir, ZoneInfo(settings.timezone))
        if args.rules_only:
            settings.llm, settings.service_saved = "mock", False
        elif settings.uses_model and not settings.model_key_set():
            settings.llm = "mock"
        shadow.run(settings, days=args.days, rules_only=args.rules_only or not settings.uses_model,
                   answers=args.answers, inbox=args.inbox, out=args.out, keys=args.keys,
                   calendar=calendar, query=args.query)
        return 0
    if args.command == "seed":
        from . import seed

        api = seed.gmail_api(settings, removing=args.remove)
        if args.remove:
            seed.remove(api, settings.label_prefix)
        else:
            seed.put(api, args.folder, settings.owner_email, settings.label_prefix)
        return 0

    if args.command in ("serve", "db"):
        import json

        if args.state:
            settings.state_dir, settings.trace_dir = args.state / "state", args.state / "traces"
            settings.stop_file = settings.state_dir / "STOP"
            if (args.state / "keys.md").exists():  # a saved demo keeps its own keys file beside its state
                settings.keys_file = args.state / "keys.md"
            if not settings.state_dir.is_dir():
                print(f"no state folder at {settings.state_dir}", file=sys.stderr)
                return 1
            saved_service(settings)
        if args.command == "db":
            from .store import Store

            store = Store.for_settings(settings)
            print(json.dumps({"database": str(store.path), "sync": store.sync(settings), **store.totals()}, indent=2))
            return 0
        if args.mock:
            settings.mode = "mock"
        if args.mock_llm:
            settings.llm, settings.service_saved = "mock", False
        if args.inbox:
            settings.mock_inbox_dir = args.inbox
        if args.poll:
            settings.poll_seconds = max(5, args.poll)
        if settings.uses_model and not settings.model_key_set():
            print(missing_key(settings), file=sys.stderr)
            settings.llm = "mock"
        from .service import serve as run_service

        return run_service(settings, port=args.port, worker=not (args.read_only or args.state))

    if args.command == "stop":
        from .web import engage_kill_switch

        cancelled = engage_kill_switch(settings, "stop command")
        print(f"Kill switch engaged ({settings.stop_file}). A running agent cancels its pending calls and exits."
              + (f" Cancelled {len(cancelled)} queued send(s)." if cancelled else ""))
        if args.hard:
            from .safety import hard_kill

            result = hard_kill(settings)
            print("Hard stop: Google token " + ("revoked and " if result["revoked_at_google"] else "")
                  + ("deleted." if result["deleted_locally"] else "not found (nothing to revoke).")
                  + " Run `python -m steward auth` to sign in again.")
        return 0
    if args.command == "offer":
        from . import learn
        from .ledger import Ledger

        offer = {o["id"]: o for o in learn.offers(Ledger(settings.state_dir))}.get(args.oid)
        if offer is None or offer["status"] != "open":
            print(f"No open offer {args.oid}.", file=sys.stderr)
            return 1
        try:
            learn.write_answer(settings.state_dir, args.oid, args.word == "yes", source="cli")
        except FileExistsError:
            print(f"{args.oid} already has an answer waiting for the next run.", file=sys.stderr)
            return 1
        print(f"Answer {args.word} to {args.oid} saved; the next run applies it"
              + (" and the key is in force from the run after." if args.word == "yes" else "."))
        return 0
    if args.command == "notice":
        return _notice(settings, args)
    if args.command == "answer":
        from .ask import write_mock_answer

        if settings.mode != "mock":
            print("With Gmail, answer by replying to the question email from your own account.", file=sys.stderr)
            return 1
        try:
            path = write_mock_answer(settings, args.qid, args.word.upper())
        except LookupError as exc:
            print(str(exc).strip("'\""), file=sys.stderr)
            return 1
        print(f"Answer {args.word.upper()} to {args.qid} written as an owner reply ({path.name}); "
              "the next run acts on it.")
        return 0
    if args.command == "ask":
        from .ask_steward import build_answer
        from .clock import now_utc

        if args.state:
            settings.state_dir, settings.trace_dir = args.state / "state", args.state / "traces"
        print(build_answer(settings, " ".join(args.question), now_utc())["body"])
        return 0
    if args.command == "check-send":
        import json

        from .agentdoor import check_send

        try:
            request = json.loads(sys.stdin.read() or "null")
        except ValueError:
            request = None
        verdict = check_send(settings, request)
        print(json.dumps(verdict))
        return 0 if verdict["allowed"] else 1
    if args.command == "mcp":
        from .agentdoor import serve_mcp

        serve_mcp(settings, sys.stdin, sys.stdout)
        return 0
    if args.command == "policy":
        from .guard import policy_markdown

        print(policy_markdown())
        return 0
    if args.command == "resume":
        from .safety import release

        release(settings.stop_file)
        print("Kill switch released.")
        return 0
    if args.command == "auth":
        from .backends import google_credentials

        google_credentials(settings, interactive=True, fresh=True)
        print(f"Signed in. Token saved to {settings.google_token_path} (keep it out of git). "
              "Google ends this sign-in after 7 days while the app is in testing; Steward warns from day 5.")
        return 0
    if args.command == "web":
        from .web import serve

        serve(settings, port=args.port)
        return 0
    if args.command == "monitor" and args.trace is None:
        try:
            follow_dir(settings.trace_dir)
        except KeyboardInterrupt:
            pass
        return 0
    if args.command in ("monitor", "replay"):
        trace = args.trace or latest_trace(settings.trace_dir)
        if trace is None:
            print("no traces yet", file=sys.stderr)
            return 1
        path = trace
        if args.command == "monitor":
            follow(path)
            return 0
        from .replay import check, timeline

        if args.check:
            return 0 if check(path, settings) else 2
        timeline(path)
        return 0

    from .agent import run_forever, run_once, send_digest, KillSwitch, Guard, Tracer, build_backends, pick_now

    if args.command == "digest":
        mailbox, _ = build_backends(settings)
        tracer = Tracer(settings.trace_dir)
        now = pick_now(settings, [])
        tracer.event("run_start", "digest only")
        send_digest(settings, mailbox, Guard(settings, now), tracer, KillSwitch(settings.stop_file), now)
        tracer.event("run_end", "digest done")
        tracer.close()
        return 0

    if args.mock:
        settings.mode = "mock"
    if args.mock_llm:
        settings.llm, settings.service_saved = "mock", False
    if args.inbox:
        settings.mock_inbox_dir = args.inbox
    if args.dry_run:
        settings.dry_run = True
    if settings.uses_model and not settings.model_key_set():
        print(missing_key(settings), file=sys.stderr)
        settings.llm = "mock"
    echo = None if args.quiet else sys.stdout
    url = None
    if args.web:
        from .web import serve

        url = serve(settings, port=args.port, background=True)[0].link  # the address with the page key
        print(f"Steward monitor: {url}", file=sys.stderr, flush=True)
        if args.open:
            import webbrowser

            webbrowser.open(_opener(settings, url + "#week"))
    if settings.dry_run and not args.once:
        # A dry run changes nothing, so polling would re-read the same emails every cycle.
        print("dry run: one pass only.", file=sys.stderr)
        args.once = True
    from .service import AgentLock, AlreadyRunning

    try:  # one agent per state folder: `run` and `serve` refuse to work the same mailbox twice
        lock = AgentLock(settings.state_dir).acquire("run --once" if args.once else "run")
    except AlreadyRunning as exc:
        print(str(exc), file=sys.stderr)
        return 3
    code, stopped = 0, True
    with lock:
        if args.once:
            summary = run_once(settings, echo=echo, with_digest=args.digest)
            print(f"\ntrace: {summary['trace']}\nsummary: {summary}")
            code = 0 if summary["status"] in ("ok", "killed", "cost_cap") else 1
            stopped = summary["status"] == "killed"
        else:
            run_forever(settings, echo=echo)
    if url and stopped:  # the lock is released: the agent has stopped, only the page is left
        _keep_page(url)
    return code


def _notice(settings, args) -> int:
    """`python -m steward notice`: look at the Sent mail now (or, while an agent is running, at its next run)."""
    from . import learn, noticed
    from .agent import Tracer, build_backends, notice, pick_now
    from .backends import MockMailbox
    from .ledger import Ledger
    from .service import AgentLock, AlreadyRunning

    if args.mock or args.sent:
        settings.mode = "mock"
    noticed.ask_again(settings.state_dir)
    try:
        lock = AgentLock(settings.state_dir).acquire("notice")
    except AlreadyRunning:
        print("Steward is running; it looks at your Sent mail at its next run. The offers then wait on the "
              "approval page (/inbox).")
        return 0
    with lock:
        mailbox: Mailbox
        if args.sent:
            folder_mailbox = MockMailbox(settings.mock_inbox_dir, settings.state_dir, settings.owner_email)
            folder_mailbox.owner_sent = args.sent
            mailbox = folder_mailbox
        else:
            mailbox = build_backends(settings)[0]
        tracer = Tracer(settings.trace_dir, echo=None)
        tracer.event("run_start", "notice only")
        from .retry import Resilient
        from .safety import KillSwitch

        guarded = Resilient(mailbox, settings, tracer, KillSwitch(settings.stop_file))  # retries and timeouts
        result = notice(settings, Ledger(settings.state_dir), guarded, tracer, pick_now(settings, []))
        tracer.event("run_end", "notice done")
        tracer.close()
    if result is None:
        print("Nothing looked at (dry run, or the Sent mail could not be read; see the trace).", file=sys.stderr)
        return 1
    print(f"Read {result['emails']} emails you sent in the last {noticed.DAYS} days.")
    for offer in result["offers"]:
        print(f"  {offer['id']}: {learn.question_text(offer)}")
    for skip in result["skipped"]:
        print(f"  not offered: {skip['who']} ({skip['why']})")
    if result["offers"]:
        print("Answer on the approval page (/inbox), or: python -m steward offer <id> yes (or no).")
    else:
        print("No new starting keys to offer.")
    return 0


def _keep_page(url: str) -> None:
    """After a stop under --web, keep the monitor up (the agent has stopped) so the kill report can be read."""
    import signal
    import threading

    signal.signal(signal.SIGINT, signal.default_int_handler)  # the kill switch's handler is no longer needed
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    print(f"Steward stopped. The monitor stays up at {url} to show what happened; Ctrl-C to close it.",
          file=sys.stderr, flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
