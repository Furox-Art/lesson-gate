# Persistent agent adapter (0.4.0)

The adapter uses the same ledger as lesson_gate.py. It runs with Python 3.11+
and uses the standard library. Verification requires Linux Bubblewrap; the
adapter intentionally has no unsandboxed checker fallback.

## Learn a correction

Set AGENT to the path of lesson_agent.py. The trusted host records expected and
actual behavior. When the correction has a supported structured rule, the
adapter creates a fixed checker and contrasting fixtures, promotes the lesson
and verifies it without requiring model-generated code.

```sh
python3 "$AGENT" learn --scope project:demo --category broken_output \
  --expected "Do not emit placeholder text" --actual "Output included TODO" \
  --rule forbid --value TODO
```

Supported kinds: contains, forbid, prefix, suffix, json-key (top-level JSON
object key). Rules are literal and case-sensitive. Use --rule and --value
together; omit both to record a correction that requires a custom control.
A nonzero learn exit means the lesson is not verified or an error occurred.
An escaped recurrence with the same control cannot silently be re-certified.
Keep task scopes specific to avoid imposing incompatible output contracts.

## Recall across sessions

```sh
python3 "$AGENT" recall --scope project:demo --query "prepare response"
```

The adapter returns JSON with full IDs, rules, statuses, recurrence and
blocked-attempt counts, and normalized token-overlap scores. It includes
user-scoped rules and all requested scopes, even when scores are zero.
It does not guess that two semantically similar corrections are identical.

## Run a candidate-generation worker

The host configures the executable and explicitly authorizes its use. The
worker must be candidate-only: no external side effects, no direct delivery,
no ledger writes. It receives one UTF-8 JSON request on stdin with task,
rules, attempt, and feedback. It returns exactly one JSON object on stdout:

```json
{"candidate":"the proposed answer"}
```

Example invocation:

```sh
python3 "$AGENT" task --scope project:demo --task "Prepare answer" \
  --attempts 3 -- python3 candidate_worker.py
```

The start gate blocks unresolved applicable lessons. The adapter supplies
persistent rules to the worker and independently verifies its candidate.
On intentional output rejection, the feedback identifies the failed rules;
the worker gets another opportunity to generate a corrected candidate.
The default budget is 3 attempts, with a maximum of 5. Worker failures and
malformed responses are recorded without raw output, and are not retried.
Unrunnable checks or unresolved lessons block delivery. Only successful
candidate bytes go to stdout; diagnostic messages go to stderr.

The worker is a trusted host-configured process, not a sandboxed checker.
Use OS-level permissions or a separate service/container to prevent workers
from modifying the ledger, checkpoint, or host. The host must enforce the
adapter as the sole delivery route. The repository does not automatically
install a Qoder, Codex, Claude Code, or ChatGPT hook or include an LLM.

## Memory integrity checkpoint

Keep the checkpoint outside the ledger, under trusted host control.

```sh
python3 "$AGENT" checkpoint save --checkpoint /trusted/lesson-anchor.json
python3 "$AGENT" checkpoint check --checkpoint /trusted/lesson-anchor.json
python3 "$AGENT" task --scope project:demo --task "Prepare answer" \
  --anchor /trusted/lesson-anchor.json -- python3 candidate_worker.py
```

The checkpoint contains a byte length and SHA-256 digest of the ledger prefix.
Appending legitimate events is allowed; truncation or modification of that
prefix is rejected. A task with an anchor checks it before generation and
delivery. The trusted host should advance it after trusted writes and back up
the ledger and controls separately. This detects changes to the anchored
prefix, not forged append events or tampering with the checkpoint itself.
It is not encryption, authentication, or disaster recovery.

## Remaining boundaries

Only the supported declarative rules are automatically compiled. Other
corrections need a custom checker or host-provided control. The worker must
actually generate better candidates from feedback. General semantic error
detection and guaranteed correction of arbitrary model errors are not supplied.
Persistent recall is external to the model; model weights are not changed.
