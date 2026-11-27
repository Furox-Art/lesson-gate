# Host integration contract (0.3.0)

The trusted host, not the model, must enforce the lifecycle. Configure the same
ledger location, Python interpreter, and applicable scopes for every call.
All examples use a shell variable GATE containing only the script path:
```sh
GATE="$HOME/.qoder/skills/lesson-gate/scripts/lesson_gate.py"
python3 "$GATE" gate --phase start --scope project:demo
```

## Events and boundaries

| Host event | Action | Host behavior |
|---|---|---|
| Normal task start | gate --phase start | Exit 0 permits work; nonzero routes to remediation, not normal execution |
| User correction or QA defect | add with correction/self_audit and expected/actual | Persist before resuming |
| Known escaped recurrence | recur LESSON_ID | Previous proof becomes unverified |
| Failed tool command | run wrapper or add with command_failure | Record nonsecret failure evidence |
| Control repair | promote, then verify | Require distinct fixtures, same checker, and proof; escaped recurrence requires revised bytes |
| Candidate response/file | gate --phase delivery --artifact FILE | Deliver the exact tested bytes only on exit 0 |
| Rejected candidate | correct and retry | blocked_attempts counts intentional output rejection; checker errors fail closed |

The host should stage the candidate in a private directory, prevent concurrent
modification, and deliver only that snapshot. Always use explicit scopes;
user-scoped rules are included automatically. Do not allow the model to turn off
the host gate, modify the trusted ledger directly, or substitute a different
candidate after verification. The CLI does not supply those access controls.

## Real output control example

Create a self-contained checker, good fixture and bad fixture. The following
example only validates a simple formatting rule; it is not evidence of semantic
or factual correctness.

```python
# checker.py
import pathlib, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
raise SystemExit(0 if text.endswith("\n") else 1)
```

Write good.txt with a trailing newline and bad.txt without one. Record the
lesson, then promote and verify using the full returned ID:

```sh
python3 "$GATE" add --scope project:demo --trigger correction --category broken_output \
  --expected "response ends in newline" --actual "missing trailing newline"
python3 "$GATE" promote LESSON_ID --positive "python3 checker.py good.txt" \
  --negative "python3 checker.py bad.txt" --target output
python3 "$GATE" verify --scope project:demo
python3 "$GATE" gate --phase start --scope project:demo
python3 "$GATE" gate --phase delivery --scope project:demo --artifact staged.txt
```

Use the same interpreter as the CLI. All output-target checks in the chosen
scopes run on the candidate, so choose scopes that fit the output contract.
The current implementation accepts one staged file up to 16 MiB for live checks.

## Command host adapter

```sh
python3 "$GATE" guard --scope project:demo --also-scope repo:owner/name \
  --label generate -- python3 generate.py
```

Guard withholds command stdout until both gates pass. It does not roll back
filesystem changes, network requests, external side effects or stderr; the
caller must isolate and authorize the host command separately. The guard
process's own diagnostics are not staged output. For interactive chat, the
platform must wire correction events and the response-delivery hook itself.
No particular agent platform is installed or automatically hooked by this
repository.

## Measuring effectiveness

Track observed escaped recurrences, blocked attempts, open lessons, and
review-required IDs via stats --json. Compare rates per task against a baseline
with the same tasks and model, distinguishing blocked attempts from escaped
errors. A checker passing fixtures only demonstrates the encoded behavior;
it cannot establish general learning, coverage of unseen variants, or
the absence of future mistakes.
