"""`steward exam`: score Steward on test sets offline, with the model or the built-in rules.

A test set is a folder holding `emails.jsonl` (the emails) and `answers.jsonl` (what should happen,
written blind by someone else), and optionally `SHA256SUMS`. The exam reads the files, runs every
email through the same checks, classifier and policy as shadow mode, and writes one report per set
in the shadow report's format. Nothing is connected but the model API: no Gmail, no Calendar, and
nothing is sent, labelled, archived or booked.

- **Fixed conditions.** The owner is the address the set is written to, with no allowlist and no
  keys, so the result does not depend on whose `.env` it runs from.
- **Files untouched.** The sha256 of each file is printed before and after; if `SHA256SUMS` is
  there and does not match, that set is not run.
- **Metered, with an optional cap.** Every model call is metered at the prices in `config.py` and the
  cost is reported. There is no cap unless `--max-cost` is given; then, before a call, the exam stops if
  what this set has spent plus the dearest call so far could pass it, writes what it finished and says
  where it stopped.
  Three emails in a row that cannot be classified also stop it.
- **`--mock-llm`** runs the same request code with a stand-in client (no network, no key) whose
  answers come from the built-in rules and whose token counts are estimated, so the whole path,
  the meter and the cap can be tried for free.
- **`--record` / `--replay`** (Gemini models): record writes every model answer to a folder, one file
  per request named by the sha256 of the exact request; replay answers only from that folder, with no
  network and no key, and stops the set on the first request that was not recorded. The default
  folder is `<set>/answers-<model>`, so anyone can reproduce a scored run from the repository.
"""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable

from .. import shadow
from ..config import PRICES_PER_MTOK, FALLBACK_PRICE, Settings, provider_of
from ..llm import (AnthropicClassifier, ClassifierError, GeminiClassifier, MockClassifier, RecordingTransport, ReplayMiss,
                  ReplayTransport, owner_label, render_email, SYSTEM_PROMPT)
from ..models import Category, Classification

if TYPE_CHECKING:
    from ..llm import Classifier
    from ..models import Email
    from ..signals import Signals

FIRST_CALL_RESERVE_USD = 0.01  # assumed cost of a call before any has been priced (about ten times a Haiku call)
RETRIES = 3  # extra tries for one email after a failed call, with a pause that doubles
MAX_FAILED_IN_A_ROW = 3


class BudgetStop(RuntimeError):
    pass


class ErrorStop(RuntimeError):
    pass


@dataclass
class Meter:
    cap: float | None  # None: no cap, only metered
    spent: float = 0.0
    calls: int = 0
    reasks: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    dearest: float = 0.0
    failed_emails: list[str] = field(default_factory=list)
    failed_in_a_row: int = 0
    models: Counter = field(default_factory=Counter)
    done: int = 0

    def check(self) -> None:
        reserve = self.dearest or FIRST_CALL_RESERVE_USD
        if self.cap is not None and self.spent + reserve > self.cap:
            raise BudgetStop(f"spent ${self.spent:.4f}; one more call could pass the cap of ${self.cap:.2f}")

    def add(self, meta: dict) -> None:
        cost = float(meta.get("cost_usd") or 0.0)
        reasks = int(meta.get("reasks") or 0)  # asked again after an answer that did not fit: each is a call
        self.calls += 1 + reasks
        self.reasks += reasks
        self.spent += cost
        self.dearest = max(self.dearest, cost)
        self.tokens_in += int(meta.get("input_tokens") or 0)
        self.tokens_out += int(meta.get("output_tokens") or 0)
        self.models[str(meta.get("model") or "?")] += 1

    def public(self) -> dict:
        return {"cap_usd": self.cap, "spent_usd": round(self.spent, 6), "calls": self.calls, "reasks": self.reasks,
                "input_tokens": self.tokens_in, "output_tokens": self.tokens_out,
                "models": dict(self.models), "failed_emails": list(self.failed_emails)}


class Metered:
    """The classifier, with the cap checked before every call and the cost added after it."""

    def __init__(self, inner: Classifier, meter: Meter, label: str, total: int, echo: Callable[[str], None] = print,
                 pause: float = 1.0):
        self.inner, self.meter, self.label, self.total, self.echo, self.pause = inner, meter, label, total, echo, pause
        self.name = getattr(inner, "name", "?")
        self.seen = 0

    def classify(self, mail: Email, sig: Signals) -> tuple[Classification, dict]:
        self.seen += 1
        wait = self.pause
        for attempt in range(RETRIES + 1):
            self.meter.check()
            client = getattr(self.inner, "client", None)
            if client is not None and hasattr(client, "current"):  # the stand-in client answers for the email it is told about
                client.current = (mail, sig)
            try:
                cls, meta = self.inner.classify(mail, sig)
            except ClassifierError as exc:
                self.meter.add({"model": self.name})
                if attempt < RETRIES:
                    self.echo(f"  {self.label}: email {self.seen} failed ({exc}); trying again in {wait:.0f} s")
                    time.sleep(wait)
                    wait *= 2
                    continue
                self.meter.failed_emails.append(f"{self.label} {mail.id}: {exc}")
                self.meter.failed_in_a_row += 1
                if self.meter.failed_in_a_row >= MAX_FAILED_IN_A_ROW:
                    raise ErrorStop(f"{MAX_FAILED_IN_A_ROW} emails in a row could not be classified; last: {exc}") from exc
                # As in a real run: an email the model could not read is left for you.
                return Classification(category=Category.ACTION_NEEDED, summary="Could not classify this email.",
                                      needs_owner=True), {"error": str(exc)}
            self.meter.add(meta)
            self.meter.failed_in_a_row = 0
            self.meter.done += 1
            if self.seen % 10 == 0 or self.seen == self.total:
                self.echo(f"  {self.label}: {self.seen}/{self.total} emails, ${self.meter.spent:.4f} spent so far")
            return cls, meta
        raise AssertionError("unreachable")


class StandInClient:
    """For --mock-llm: answers `messages.parse` like the API, from the built-in rules, with no network."""

    base_url = "https://api.anthropic.com"

    def __init__(self, settings: Settings):
        self.rules = MockClassifier(settings)
        self.settings = settings
        self.current: tuple[Email, Signals] | None = None  # set by Metered before each call
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, *, model, max_tokens, system, messages, output_format):
        if self.current is None:
            raise RuntimeError("the stand-in client was not told which email it answers for")
        mail, sig = self.current
        parsed, _ = self.rules.classify(mail, sig)
        assert isinstance(parsed, output_format)
        prompt = messages[0]["content"]
        assert prompt == render_email(mail, sig, owner_label(self.settings), self.settings.timezone) and system == SYSTEM_PROMPT
        usage = SimpleNamespace(input_tokens=(len(system) + len(prompt)) // 4,
                                output_tokens=len(parsed.model_dump_json()) // 4)
        return SimpleNamespace(model=f"{model} (stand-in, no network)", usage=usage, stop_reason="end_turn",
                               parsed_output=parsed, _request_id=None)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sums_ok(folder: Path) -> list[str]:
    """Lines of SHA256SUMS that do not match the files beside it (empty if all match or there is none)."""
    sums = folder / "SHA256SUMS"
    if not sums.is_file():
        return []
    bad = []
    for line in sums.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        want, name = parts[0].lower(), parts[1].lstrip("*")
        target = folder / name
        if not target.is_file() or digest(target) != want:
            bad.append(name)
    return bad


def set_owner(emails: Path) -> str:
    """The address the set is written to: the commonest To."""
    tos: Counter[str] = Counter()
    for line in emails.read_text(encoding="utf-8").splitlines():
        if line.strip():
            to = json.loads(line).get("to") or ""
            for a in (to if isinstance(to, list) else str(to).split(",")):
                if "@" in a:
                    tos[a.strip().strip("<>").lower()] += 1
    return tos.most_common(1)[0][0] if tos else "owner@example.com"


def exam_settings(base: Settings, owner: str, scratch: Path) -> Settings:
    s = copy.deepcopy(base)
    s.owner_email = owner
    s.allowlist, s.env_allowlist, s.never = [], None, []
    s.keys_file = scratch / "no-keys.md"  # no keys: who may book without asking is nobody
    s.state_dir, s.trace_dir = scratch / "state", scratch / "traces"
    s.stop_file = s.state_dir / "STOP"
    s.dry_run = True
    return s


def expand(sets: list[Path]) -> list[Path]:
    """A folder that is not a set itself but holds sets stands for those sets, in name order."""
    out: list[Path] = []
    for folder in sets:
        inner = sorted(p for p in folder.iterdir() if (p / "emails.jsonl").is_file()) if folder.is_dir() else []
        out += inner if inner and not (folder / "emails.jsonl").is_file() else [folder]
    return out


def run(base: Settings, sets: list[Path], *, rules_only: bool = False, mock_llm: bool = False, model: str = "",
        max_cost: float | None = None, out: Path = Path(".steward/exam"), echo: Callable[[str], None] = print,
        pause: float = 1.0, record: bool = False, replay: bool = False, recordings: Path | None = None) -> int:
    """0 when every set ran; 1 if a set's files were missing or changed; 2 if the cap, errors or a replay miss
    stopped it. With `record` or `replay`, model answers are written to or read from `recordings/<set>`, or
    `<set>/answers-<model>` when `recordings` is not given."""
    kind = "rules" if rules_only else "model"
    sets = expand(sets)
    totals = Meter(cap=max_cost * max(1, len(sets)) if max_cost is not None else None)  # all sets together, for the last line
    names = [p.name for p in sets]
    if len(set(names)) != len(names):
        names = [f"{i + 1}-{p.name}" for i, p in enumerate(sets)]
    if not rules_only:
        model = model or base.model
    if record or replay:
        if record and replay or rules_only or mock_llm or provider_of(model) != "gemini":
            echo("--record and --replay work with a Gemini model only, one at a time, and not with --rules or --mock-llm.")
            return 1
    if not rules_only:
        p_in, p_out = PRICES_PER_MTOK.get(model, FALLBACK_PRICE)
        echo(f"Model {model}{' (stand-in, no network)' if mock_llm else ''}"
             f"{'; answers replayed from recordings, no network' if replay else '; answers recorded' if record else ''}; priced at ${p_in}/${p_out} per million "
             f"tokens in/out; {f'cap ${max_cost:.2f} per set' if max_cost is not None else 'no spending cap'}.")
    results, code = [], 0
    for folder, name in zip(sets, names):
        emails, answers = folder / "emails.jsonl", folder / "answers.jsonl"
        if not (emails.is_file() and answers.is_file()):
            echo(f"{name}: no emails.jsonl and answers.jsonl in {folder}; not run")
            code = max(code, 1)
            continue
        bad = sums_ok(folder)
        if bad:
            echo(f"{name}: SHA256SUMS does not match {', '.join(bad)}; not run")
            code = max(code, 1)
            continue
        before = {p.name: digest(p) for p in (emails, answers)}
        echo(f"{name}: sha256 before  emails {before['emails.jsonl']}  answers {before['answers.jsonl']}")
        dest = out / name
        dest.mkdir(parents=True, exist_ok=True)
        meter = Meter(cap=max_cost)  # each set has its own cap, if one was given
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            settings = exam_settings(base, set_owner(emails), scratch)
            who = folder / "owner.json"  # the set's made-up owner: their name and any other address of theirs
            if who.is_file():
                info = json.loads(who.read_text(encoding="utf-8"))
                settings.owner_email = str(info.get("address") or settings.owner_email).lower()
                settings.owner_name = str(info.get("name") or "")[:80]
                settings.owner_other_addresses = [str(a).lower() for a in info.get("other_addresses", [])]
            total = sum(1 for line in emails.read_text(encoding="utf-8").splitlines() if line.strip())
            classifier, label = None, ""
            answers_dir: Path | None = None
            inner: Classifier
            if not rules_only:
                settings.llm, settings.model = ("anthropic" if mock_llm else provider_of(model)), model
                answers_dir = (recordings / name if recordings else folder / f"answers-{model}") if record or replay else None
                if settings.llm == "gemini" and answers_dir is not None and replay:
                    inner = GeminiClassifier(settings, transport=ReplayTransport(answers_dir))
                elif settings.llm == "gemini":
                    gemini = GeminiClassifier(settings)
                    if answers_dir is not None and record:
                        gemini.transport = RecordingTransport(gemini.transport, answers_dir)
                    inner = gemini
                else:
                    inner = AnthropicClassifier(settings, client=StandInClient(settings) if mock_llm else None)
                classifier = Metered(inner, meter, name, total, echo, pause)
                label = (f"Classifier: model {model}{' (stand-in client, no network: answers from the rules)' if mock_llm else ''}"
                         f"{f' (answers replayed from {answers_dir}, no network)' if replay else ''}")
            stopped = ""
            summary: dict | None = None
            try:
                summary = shadow.run(settings, days=30, rules_only=rules_only, answers=answers, inbox=emails,
                                     out=scratch / "report", echo=None, classifier=classifier, classifier_name=label)
            except (BudgetStop, ErrorStop, ReplayMiss) as exc:
                stopped = str(exc)
        for k in ("spent", "calls", "reasks", "tokens_in", "tokens_out"):
            setattr(totals, k, getattr(totals, k) + getattr(meter, k))
        after = {p.name: digest(p) for p in (emails, answers)}
        echo(f"{name}: sha256 after   emails {after['emails.jsonl']}  answers {after['answers.jsonl']}"
             f"  ({'unchanged' if after == before else 'CHANGED'})")
        if after != before:
            code = max(code, 1)
        if summary is None:
            done = classifier.seen - 1 if classifier else 0
            note = dest / f"report-{kind}-STOPPED.md"
            note.write_text(f"# Exam stopped on {name}\n\n{stopped}.\n\nEmails of this set classified before the stop: "
                            f"{done} of {total}. No report was written for this set; the next set, if any, has its own cap.\n\n"
                            f"Spent ${meter.spent:.4f}{f' of ${max_cost:.2f}' if max_cost is not None else ''} in {meter.calls} calls "
                            f"({meter.tokens_in} tokens in, {meter.tokens_out} out).\n", encoding="utf-8")
            echo(f"{name}: STOPPED. {stopped}. Written: {note}")
            code = 2
            continue
        if not rules_only:
            summary["cost"] = meter.public()
        md = shadow.report_md(summary)
        md += (f"\nOwner: the address the set is written to. Allowlist and keys: none. Files: "
               f"{emails.name} sha256 {after['emails.jsonl']}, {answers.name} sha256 {after['answers.jsonl']}.\n")
        if not rules_only:
            failed = [f for f in meter.failed_emails if f.startswith(name + " ")]
            md += (f"\n## Model calls (this set)\n\nSpent ${meter.spent:.4f}{f' of the ${max_cost:.2f} cap' if max_cost is not None else ' (no cap)'} in "
                   f"{meter.calls} calls ({meter.reasks} of them asked again because an answer did not fit the schema): "
                   f"{meter.tokens_in} tokens in, {meter.tokens_out} out. Model as reported by the "
                   f"API: {', '.join(f'{m} ({n})' for m, n in meter.models.items())}. Emails in this set the model could "
                   f"not classify (left for you, as in a real run): {len(failed)}"
                   + (": " + "; ".join(failed) if failed else "") + ".\n")
            if answers_dir:
                md += (f"\nModel answers {'replayed from' if replay else 'recorded to'} `{answers_dir}`"
                       f"{' (no network, no key)' if replay else ''}.\n")
        summary["hashes"] = {f"{name}/{k}": v for k, v in after.items()}
        (dest / f"report-{kind}.md").write_text(md, encoding="utf-8")
        (dest / f"report-{kind}.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        results.append((name, summary))
        echo(f"{name}: recall {summary['important'] - summary['missed']}/{summary['important']}, "
             f"asked {summary['counts'][shadow.ASKED]} + left {summary['counts'][shadow.LEFT]} "
             f"(answers say ask {summary['should_counts'].get('ask', 0)}), stopped "
             f"{summary['confusion']['block']['block']} of {summary['should_counts'].get('block', 0)} frauds, "
             f"stopped wrongly {summary['confusion']['auto']['block'] + summary['confusion']['ask']['block']}, "
             f"importance right (P2) {summary['importance_agree']}/{summary['importance_judged']} "
             f"({(summary['importance_accuracy'] or 0) * 100:.0f}%). "
             f"Report: {dest / f'report-{kind}.md'}")
    if not rules_only:
        echo(f"Spent ${totals.spent:.4f} in all ({len(sets)} set(s), {f'cap ${max_cost:.2f} each' if max_cost is not None else 'no cap'}) in {totals.calls} calls "
             f"({totals.tokens_in} tokens in, {totals.tokens_out} out).")
    return code
