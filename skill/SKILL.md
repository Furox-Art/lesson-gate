---
name: lesson-gate
description: Deterministic mistake ledger for agent self-correction. Use when the user corrects you or says a result is wrong, when any command, test, or CI step exits non-zero, when a QA check finds a defect, at the start of a task to load applicable rules, and before commit or delivery to verify that every lesson is enforced by an executable check.
---

# lesson-gate

A mistake is not learned because it was written down. It is learned only when an executable check proves it: the same Python checker exits 0 on the good fixture and exactly 1 on the bad fixture.

## Status model

| status | meaning |
|---|---|
| `open` | recorded, no control |
| `promoted` | a check exists, not proven |
| `verified` | positive exits 0, negative exits 1, proof recorded |

Only `verified` counts as learned. `preflight` exits 1 while any matched lesson is not verified unless the caller passes `--allow-unverified` and states why in the answer.

## Persistent agent adapter (0.6.0)

The host can use the platform-neutral `scripts/lesson_agent.py` adapter
for structured correction capture, automatic declarative controls, ranked
persistent recall, bounded candidate repair, and optional trusted checkpoints.
Use revise to update an existing control, suggest to find potentially related
lessons, and audit to check an actual staged artifact and obtain its digest.
Never deliver different bytes from the audited candidate. Similarity scores
are suggestions only; confirm recurrence before linking lessons.
See [agent adapter](references/agent-adapter.md) for the executable protocol.

The host must supply the candidate-generation worker and enforce the delivery
boundary. The adapter does not install or intercept a particular chat product.
Arbitrary natural-language corrections remain open until an appropriate control
is provided. Recall ranks lexical similarity; it does not automatically merge
different lessons.

## Host-enforced active learning

When a host provides lifecycle hooks, require these commands and honor their exit codes:

- Before normal work: `python3 <skill-dir>/scripts/lesson_gate.py gate --phase start`. Add repeated scope arguments if the project/repo are known. Do not hide unresolved lessons using keywords.
- Record corrections with add; for a known lesson that escaped the control, use recur ID. An escaped recurrence invalidates its proof and requires a revised checker or fixtures.
- Perform remediation separately using run if necessary; promote the revised control and verify it.
- Stage the actual response or file and call gate --phase delivery --artifact FILE. For an output-specific rule, promote with --target output. A rejected output is not deliverable; correct it and retry.
- For host commands, use guard --scope K:V --label LABEL -- COMMAND to stage stdout and enforce both gates.

A blocked attempt means the control worked; it is counted without invalidating its proof. An escaped recurrence means the control or host failed and requires review. Do not substitute fixture-only validation for a real output check. Read [host integration](references/host-integration.md) for the host contract.

## Automatic capture (do not wait for a manual call)

Run these on every turn:

1. **User correction.** When the user says no, wrong, "değil", "yanlış", or corrects a fact or file, record expected vs actual with `add --trigger correction`.
2. **Non-zero exit.** When any command, test, or CI step fails, record `add --trigger command_failure` (or `ci_failure`) with the command and exit code as evidence.
3. **Pre-delivery self-audit.** Before delivering an answer or file, check instruction coverage and QA; every deviation becomes `add --trigger self_audit`.

The ledger defaults to `~/.qoder/lesson-gate`; override with `--store` or `LESSON_GATE_HOME`.

## Workflow

1. **Preflight before starting.**
   `node <skill-dir>/scripts/lesson_gate.cjs preflight --text "<task>" --limit 0`
   Apply every verified rule. For `open` or `promoted` results, either add a check or pass `--allow-unverified` with a one-line reason. Do not silently ignore a matched rule.
2. **Work.** Record mistakes as they happen with the triggers above.
3. **Promote what can be automated.**
   `node <skill-dir>/scripts/lesson_gate.cjs promote <id> --positive "python checker.py good.json" --negative "python checker.py bad.json"`
   Use one self-contained checker and two distinct fixtures that reproduce the expected and defective behavior. Review the checker for relevance to the lesson; matching exit codes alone cannot prove semantic correctness.
4. **Prove it.**
   `node <skill-dir>/scripts/lesson_gate.cjs verify`
   A check that cannot run is a FAIL. Never treat a skipped check as a pass.
5. **Export verified rules** into AGENTS.md or the project instructions:
   `node <skill-dir>/scripts/lesson_gate.cjs export --format agents`
6. **Commit/CI gate.** Install one of the snippets in `references/hooks.md` when the user asks for it.

If Node is unavailable, run `python3 <skill-dir>/scripts/lesson_gate.py` with the same arguments. The script requires Python 3.11+ and has no third-party dependencies.

## Commands

| command | purpose |
|---|---|
| `add --scope K:V --trigger T --category C --expected E --actual A [--evidence X] [--keywords a,b] [--dry-run]` | record a lesson; duplicate content records a repeat |
| `promote ID --positive CMD --negative CMD [--cwd DIR] [--target output] [--dry-run]` | attach an executable check |
| `verify [--scope K:V ...] [--timeout N] [--record] [--trusted-execution] [--dry-run]` | run and record every check; exit 1 on any failure or unrunnable check |
| `preflight [--text T] [--scope K:V ...] [--limit N] [--allow-unverified]` | print applicable rules; exit 1 on matched unverified debt |
| `gate --phase PHASE [--scope K:V ...] [--timeout N] [--artifact FILE] [--trusted-execution]` | strict task boundary; exit 1 when blocked |
| `guard --scope K:V [--also-scope K:V] --label LABEL [--trigger command_failure\|ci_failure] [--timeout N] [--trusted-execution] -- COMMAND ...` | enforce both gates and stage stdout |
| `recur ID [--dry-run]` | invalidate a lesson after recurrence |
| `run --scope K:V --label LABEL [--trigger command_failure\|ci_failure] -- COMMAND ...` | execute an authorized command and capture failure |
| `stats [--json]` | counts, recurrence, open debt |
| `export [--format agents\|json] [--include-open]` | verified rules, timestamps excluded; `json` emits one deterministic JSON object |

All commands accept `--store DIR`. `lesson_agent.py` (same directory) takes `--store DIR [--timeout N]` plus `learn`, `revise`, `suggest`, `audit`, `recall`, `task`, or `checkpoint`; see `references/agent-adapter.md`.

Ledger commands add, promote, verify and recur support `--dry-run` and writes zero bytes. Checker commands use POSIX-style splitting and one self-contained Python checker plus one fixture argument; use forward slashes on Windows.

## Secrets

Do not put tokens, passwords, or private URLs in `expected`, `actual`, or `evidence`. The ledger is plain text.

## Determinism contract

- The lesson id is a SHA-256 over scope, category, and normalized expected/actual. Key order and extra whitespace do not change it.
- The ledger is append-only JSONL: sorted keys, LF endings, one trailing newline per event.
- `export` excludes timestamps and is byte-identical across runs and `PYTHONHASHSEED` values.
- A corrupt or unreadable ledger exits 2 and writes nothing (fail-closed).

## Verification and trust boundaries

- A promoted check must use the same Python interpreter and checker script for both cases, with distinct good/bad files. The checker must be self-contained and use the standard library. Return 0 for acceptance, 1 for intentional rejection; crashes, missing inputs and other exit codes fail verification.
- By default, verification runs in Bubblewrap on Linux using an isolated network, a cleared environment, read-only system runtime and only snapshots of the checker and current fixture. It fails closed if the sandbox is unavailable. Other platforms can use the explicit `--trusted-execution` option **only for reviewed, trusted code**; this is not a sandbox.
- Every real verify writes a proof (including failure); `--record` is accepted for compatibility. A proof is tied to the check event, checker and fixture bytes, and Python version. Old unhashed proofs become unverified until rechecked. Check paths are local to the environment; re-promote with valid paths on another machine.
- Runtime validation checks event fields, IDs, event order and proof consistency. The local ledger is not cryptographically authenticated: anyone with write access can forge consistent records. File locking coordinates local cooperating processes, not distributed writers.
- A human or trusted host must review whether the checker actually measures the lesson. The protocol cannot establish semantic correctness or prove that the agent will never repeat a mistake.

## Host integration

Wrap explicitly authorized host commands to capture their nonzero exits without relying on the agent to remember:

```sh
python3 <skill-dir>/scripts/lesson_gate.py run --scope project:demo --label build -- python3 build.py
```

The wrapper preserves the command exit code and records only the supplied nonsecret label and exit status, not arguments or output. It executes the caller-supplied host command outside the checker sandbox; use only authorized commands. CI can pass `--trigger ci_failure`. Correction and self-audit events still require a host adapter invoking add. Without such hooks the skill does not monitor the host automatically. Omit scope in preflight to include all scopes, or repeat --scope for applicable project/repo scopes. Multiword keywords match contiguous token phrases.

## Limits

- A skill cannot retrain the model and cannot run as a daemon. The skill cannot intercept every host event by itself. Command failures can be captured by the run wrapper; corrections and self-audits require host hooks.
- A check covers only the exact failure it encodes. A different variant is a new lesson.
- Lessons without an executable check stay `open`; `stats` shows that debt.
- The ledger is not encrypted and is not a substitute for repository review.

## Resources

- `references/schema.json` - event schema for the JSONL ledger.
- `references/hooks.md` - pre-commit and GitHub Actions snippets.
- `references/agent-adapter.md` - executable protocol of the persistent agent adapter.
- `references/host-integration.md` - host integration contract for chat and file hosts.
