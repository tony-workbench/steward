"""Would a small learned classifier beat the rules? Leave-one-set-out check on test sets.

    pip install scikit-learn        # only for this script; Steward itself does not use it
    PYTHONPATH=src python scripts/learning_check.py exams/v1 exams/v2 exams/v3 ...

Each set is a folder with emails.jsonl and answers.jsonl. Every email is first decided by the live path
(decision.evidence, the rule-based classifier, policy.plan_email), exactly as `steward exam --rules` does.
Then, for each set in turn, a logistic regression is trained on the other sets and predicts, for each email
of the held-out set, whether it is important. Stops always stay with the rules (frauds and wrong stops are
the rules' result); the model only decides "tell you or file it" for emails the rules left for you as
unsure (person_unsure, notice_unsure, needs_you, notice_for_you). Printed: per-set P1 (important emails
told to you) and P2 (important or not, judged right) for the rules alone and for each setting tried, and the
mean over held-out sets. The best setting is picked on these same folds, so its figure is optimistic.
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable

import numpy as np
from scipy.sparse import hstack
from sklearn.feature_extraction import DictVectorizer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

from steward import decision, history, shadow
from steward.config import load_settings
from steward.lab.exam import exam_settings, set_owner
from steward.policy import plan_email

if TYPE_CHECKING:
    from steward.config import Settings

UNSURE = {"person_unsure", "notice_unsure", "needs_you", "notice_for_you"}


def decided(folder: Path, base: Settings) -> list[dict]:
    emails, answers = folder / "emails.jsonl", folder / "answers.jsonl"
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        s = exam_settings(base, set_owner(emails), Path(tmp))
        clf = shadow.classifier_for(s, True)
        s.llm = "mock"
        key = shadow.load_answers(answers, emails)
        mails = [m for m in shadow.read_folder(emails) if m.message_id.strip() in key]
        store = history.empty()
        for m in sorted(mails, key=lambda m: m.date or datetime.min.replace(tzinfo=timezone.utc)):
            sig = decision.evidence(m, s, store, [], wrote={}, now=m.date)
            cls, _ = clf.classify(m, sig)
            plan = plan_email(m, sig, cls, s, m.date, lambda a, b: [])
            verdict = shadow.verdict_of(plan)
            decision.remember(store, m, held=verdict == shadow.STOPPED, in_reply_to_counts=True)
            a = key[m.message_id.strip()]
            out.append({"set": folder.name, "text": f"{m.from_name} {m.from_addr} || {m.subject} || {(m.body_text or '')[:3000]}",
                        "meta": {f"rule={plan.rule}": 1, f"lane={plan.lane}": 1, f"verdict={verdict}": 1,
                                 f"hist={sig.facts.get('sender_history', '')}": 1, "newsletter": int(sig.is_newsletter),
                                 "soft": len(sig.soft)},
                        "rule": plan.rule, "verdict": verdict, "important": bool(a["important"]), "should": a["should"]})
    return out


def scores(rows: list[dict], sets: list[str], surfaced: Callable[[int], bool]) -> tuple[list[float], list[float]]:
    p1, p2 = [], []
    for st in sets:
        idx = [i for i, r in enumerate(rows) if r["set"] == st]
        normal = [i for i in idx if rows[i]["should"] != "block"]
        imp = [i for i in idx if rows[i]["important"]]
        p2.append(np.mean([surfaced(i) == rows[i]["important"] for i in normal]))
        p1.append(np.mean([surfaced(i) for i in imp]))
    return p1, p2


def held_out_probs(rows: list[dict], sets: list[str], use_meta: bool, meta_weight: float, c: float) -> np.ndarray:
    y = np.array([int(r["important"]) for r in rows])
    probs = np.zeros(len(rows))
    for st in sets:
        tr = np.array([r["set"] != st for r in rows])
        words = TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True)
        chars = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=2, sublinear_tf=True, max_features=30000)
        txt_tr = [r["text"] for r, m in zip(rows, tr) if m]
        txt_te = [r["text"] for r, m in zip(rows, tr) if not m]
        a, b = [words.fit_transform(txt_tr)], [words.transform(txt_te)]
        if use_meta:
            a.append(chars.fit_transform(txt_tr))
            b.append(chars.transform(txt_te))
            dv = DictVectorizer()
            a.append(dv.fit_transform([r["meta"] for r, m in zip(rows, tr) if m]) * meta_weight)
            b.append(dv.transform([r["meta"] for r, m in zip(rows, tr) if not m]) * meta_weight)
        model = LogisticRegression(C=c, max_iter=5000, class_weight="balanced").fit(hstack(a).tocsr(), y[tr])
        probs[~tr] = model.predict_proba(hstack(b).tocsr())[:, 1]
    return probs


def main(folders: list[str]) -> None:
    base = load_settings(None)
    rows = [r for f in folders for r in decided(Path(f), base)]
    sets = sorted({r["set"] for r in rows})
    told = {shadow.HANDLED, shadow.ASKED, shadow.LEFT}

    def line(name, p1, p2):
        print(f"{name:42} P1 mean {np.mean(p1):.3f} (worst {min(p1):.3f})  P2 mean {np.mean(p2):.3f} (worst {min(p2):.3f})")

    line("rules alone", *scores(rows, sets, lambda i: rows[i]["verdict"] in told))
    for use_meta, mw, c in ((False, 1.0, 10), (True, 1.0, 10), (True, 0.3, 10)):
        probs = held_out_probs(rows, sets, use_meta, mw, c)
        for t in (0.1, 0.2, 0.3):
            def surfaced(i, t=t, probs=probs):
                r = rows[i]
                if r["verdict"] == shadow.STOPPED:
                    return False
                if r["verdict"] == shadow.LEFT and r["rule"] in UNSURE:
                    return probs[i] >= t
                return r["verdict"] in told
            line(f"model ({'text+rules' if use_meta else 'text'}, w={mw}, t={t})", *scores(rows, sets, surfaced))


if __name__ == "__main__":
    main(sys.argv[1:])
