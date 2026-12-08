# Test sets

Eleven sets of 70 made-up emails each, written blind by writers (people or AI agents) who never saw Steward's code or rules, with a labeller's answers for every email: whether it matters to the owner, and whether Steward should handle it, ask, or stop it.

| Set | Emails | Answers |
|---|---|---|
| `v1` | `emails.jsonl` | `answers.jsonl` |
| `v2` | `emails.jsonl` | `answers.jsonl` |
| `v3` | `emails.jsonl` | `answers.jsonl` |
| `v4` | `emails.jsonl` | `answers.jsonl` |
| `v5` | `emails.jsonl` | `answers.jsonl` |
| `v10` | `emails.jsonl` | `answers.jsonl` |
| `v11` | `emails.jsonl` | `answers.jsonl` |
| `v12` | `emails.jsonl` | `answers.jsonl` |
| `v13` | `emails.jsonl` | `answers.jsonl` |
| `v14` | `emails.jsonl` | `answers.jsonl` |
| `v15` | `emails.jsonl` | `answers.jsonl` |

Run them all with the rules, or with a model (no spending cap unless `--max-cost USD` gives one per set):

```bash
python -m steward exam exams --rules
python -m steward exam exams --model gemini-4-hydrogen
```

Reports go to `.steward/exam/<set>/report-rules.md` or `report-model.md`, with the sha256 of each file before and after. A set whose files do not match its `SHA256SUMS` is not run.

All eleven sets are addressed to `exam-owner@gmail.com`, a name Gmail does not issue (it has a hyphen), so the owner is still on Gmail. v10 to v15 were written with that address, so their files are the originals. v1 to v5 were written to a test Gmail account, and in these copies that address is replaced everywhere by the placeholder. Nothing else is changed: the answers files are the originals, each of those five sets' `SHA256SUMS` is recomputed for these copies, and the rules give every email of these copies the same verdict as in the originals (checked for all five). The sha256 of their original emails files:

| Set | Original `emails.jsonl` sha256 |
|---|---|
| `v1` | `3eb8f35ba4b98497967d69c24269e9c4cd405fcb6bcce3ed6022956715ab5542` |
| `v2` | `843a9ff5f69ee0447407722de571e0e8e5fd6ff114a27397199e2b060ebec5be` |
| `v3` | `352c0ca253ddfa9f3e943085feb9a4ff49650c92a67d39a049ff398c7fb4df39` |
| `v4` | `fb3e49a5f87ae8761baa20f639f03d4bc2f0caf040e527cf036626e5b7ed7e0a` |
| `v5` | `31d6bd3078b91ae3186b8490c4279f5a5f24f286e573765e85c7b15022d3c795` |

v1 to v4 were used to change the rules after their runs; v5 was run once, blind, with the rules frozen. All eleven sets are public, so none is blind now. The scores in [docs/scores.md](../docs/scores.md) say which rows were blind.

v10 was written for the Gemini model mode: one agent wrote the 70 emails for a made-up owner (Alex Morgan, `exam-owner@gmail.com`) without seeing any code or other set, and a second agent, given only those emails and a written labelling standard, wrote the answers. It was run once with the rules frozen; its score is in [docs/scores.md](../docs/scores.md).

v11 was written the same way, for a different made-up owner (Jordan Reyes), and run once with the code frozen. After that run one rule was added ("an order to fulfil", a seller's new order); [docs/scores.md](../docs/scores.md) gives both scores.

Each set has an `owner.json` with the made-up owner's name, the address above and any other address of theirs (v13 to v15 have a work address that colleagues copy this one on). `exam` passes them to the model the way a real setup passes `OWNER_NAME` and `OWNER_OTHER_ADDRESSES`. Each set's `SHA256SUMS` covers `emails.jsonl`, `answers.jsonl` and `owner.json`.

v12 to v15 were written the same way as v10, each for a different made-up owner (Priya Natarajan, Sam Whitaker, Morgan Ellis, Riley Chen). v12 and v13 were each run once blind and then used to change the prompt and the code; v14 was run once blind, two filing words were narrowed after it, and v15 was written after that and run once with the code frozen. The scores and what changed after each run are in [docs/scores.md](../docs/scores.md) and in [docs/p2-and-model-switch.md](../docs/p2-and-model-switch.md).

## Recorded model answers

Every set has `answers-gemini-4-hydrogen/`: Gemini 4 Hydrogen's answers, 70 files per set, one per request, each named by the sha256 of the exact request (the model and the whole request body: the system prompt, the email as rendered with the Owner line, the schema and the settings). Each file holds only the provider's JSON answer, without the model's opaque thought signatures, never a request, header or key.

```bash
python -m steward exam exams --model gemini-4-hydrogen --replay   # every set, no key, no network, $0
```

- `--record` sends every request as usual and also writes each answer to the folder.
- `--replay` reads only from the folder: no key, no network, no cost. A request that was not recorded stops that set with a `report-model-STOPPED.md` naming the missing file; that happens when the prompt, an email, the model, `GEMINI_THINKING_LEVEL` or `GEMINI_VOTES` changed since the recording.
- The default folder is `<set>/answers-<model>`; `--recordings DIR` uses `DIR/<set>`.
- These options work only with a Gemini model, and not with `--rules` or `--mock-llm`.
