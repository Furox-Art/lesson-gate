---
name: lesson-gate
description: Deterministic mistake ledger for agent self-correction. Use when the user corrects you or says a result is wrong, when any command, test, or CI step exits non-zero, when a QA check finds a defect, at the start of a task to load applicable rules, and before commit or delivery to verify that every lesson is enforced by an executable check.
---

# lesson-gate

A mistake is not learned because it was written down. It is learned only when an executable check proves it: the positive command exits 0 and the negative fixture exits non-zero.

## Status model

| status | meaning |
|---|---|
| `open` | recorded, no control |
| `promoted` | a check exists, not proven |
| `verified` | positive exits 0, negative exits non-zero, proof recorded |

Only `verified` counts as learned. `preflight` exits 1 while any matched lesson is not verified unless the caller passes `--allow-unverified` and states why in the answer.

## Automatic capture (do not wait for a manual call)

Run these on every turn:

1. **User correction.** When the user says no, wrong, "değil", "yanlış", or corrects a fact or file, record expected vs actual with `add --trigger correction`.
2. **Non-zero exit.** When any command, test, or CI step fails, record `add --trigger command_failure` (or `ci_failure`) with the command and exit code as evidence.
3. **Pre-delivery self-audit.** Before delivering an answer or file, check instruction coverage and QA; every deviation becomes `add --trigger self_audit`.

The ledger defaults to `~/.qoder/lesson-gate`; override with `--store` or `LESSON_GATE_HOME`.

## Workflow

1. **Preflight before starting.**
   `node <skill-dir>/scripts/lesson_gate.cjs preflight --text "<task>" --scope user:global`
   Apply every verified rule. For `open` or `promoted` results, either add a check or pass `--allow-unverified` with a one-line reason. Do not silently ignore a matched rule.
2. **Work.** Record mistakes as they happen with the triggers above.
3. **Promote what can be automated.**
   `node <skill-dir>/scripts/lesson_gate.cjs promote <id> --positive "<command that passes now>" --negative "<command that fails on the old or bad state>"`
   The negative command must really exercise the failure. A check that never fails proves nothing.
4. **Prove it.**
   `node <skill-dir>/scripts/lesson_gate.cjs verify --record`
   A check that cannot run is a FAIL. Never treat a skipped check as a pass.
5. **Export verified rules** into AGENTS.md or the project instructions:
   `node <skill-dir>/scripts/lesson_gate.cjs export --format agents`
6. **Commit/CI gate.** Install one of the snippets in `references/hooks.md` when the user asks for it.

If Node is unavailable, run `python3 <skill-dir>/scripts/lesson_gate.py` with the same arguments. The script requires Python 3.11+ and has no third-party dependencies.

## Commands

| command | purpose |
|---|---|
| `add --scope K:V --trigger T --category C --expected E --actual A [--evidence X] [--keywords a,b]` | record a lesson; duplicate content records a repeat |
| `promote ID --positive CMD --negative CMD [--cwd DIR]` | attach an executable check |
| `verify [--record] [--timeout 120]` | run every check; exit 1 on any failure or unrunnable check |
| `preflight [--text T] [--scope K:V] [--limit N] [--allow-unverified]` | print applicable rules; exit 1 on matched unverified debt |
| `stats [--json]` | counts, recurrence, open debt |
| `export [--include-open]` | verified rules, timestamps excluded |

Every write path supports `--dry-run` and writes zero bytes. Commands are split POSIX-style and run with `shell=False`; use forward slashes in paths on Windows.

## Secrets

Do not put tokens, passwords, or private URLs in `expected`, `actual`, or `evidence`. The ledger is plain text.

## Determinism contract

- The lesson id is a SHA-256 over scope, category, and normalized expected/actual. Key order and extra whitespace do not change it.
- The ledger is append-only JSONL: sorted keys, LF endings, one trailing newline per event.
- `export` excludes timestamps and is byte-identical across runs and `PYTHONHASHSEED` values.
- A corrupt or unreadable ledger exits 2 and writes nothing (fail-closed).

## Limits

- A skill cannot retrain the model and cannot run as a daemon. "Continuous" means the triggers above run every turn plus the optional commit/CI gate.
- A check covers only the exact failure it encodes. A different variant is a new lesson.
- Lessons without an executable check stay `open`; `stats` shows that debt.
- The ledger is not encrypted and is not a substitute for repository review.

## Resources

- `references/schema.json` - event schema for the JSONL ledger.
- `references/hooks.md` - pre-commit and GitHub Actions snippets.
