# Persistent agent adapter (0.6.0)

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
object key), contains-ci, forbid-ci, min-chars, max-chars. The -ci rules use
Unicode NFKC normalization and case folding. Other text matches are literal
and case-sensitive. Length limits count Unicode code points, not graphemes;
values must be integers from 1 to 4096. Use --rule and --value
together; omit both to record a correction that requires a custom control.
A nonzero learn exit means the lesson is not verified or an error occurred.
An escaped recurrence with the same control cannot silently be re-certified.
Keep task scopes specific to avoid imposing incompatible output contracts.

## Revise existing lessons and suggest possible recurrences

Use the original full lesson ID to attach or revise a declarative control
without creating a duplicate correction or adding a false repeat event:

    python3 "$AGENT" revise LESSON_ID --rule forbid-ci --value TODO

If an escaped recurrence requires review, an unchanged control cannot be
re-certified. The trusted host must approve all control revisions. Changes
to checker or fixture bytes after promotion invalidate the control until
explicit re-promotion.

To identify related lessons before recording a correction:

    python3 "$AGENT" suggest --scope project:demo --expected "No placeholder" --actual "Placeholder appeared"

The suggestions are ranked by normalized token overlap of expected and actual
behavior. They are not semantic equivalence judgments; the host must confirm
whether to record a new lesson or report recurrence of an existing ID.

## Platform-neutral delivery audit

    python3 "$AGENT" audit --scope project:demo --artifact staged.txt

This checks a private snapshot of the actual candidate and returns a JSON
object with allowed, sha256, blocked_ids, and unverified_ids. Exit 0 means
delivery is allowed; nonzero must not release the candidate. The trusted
host must release only bytes whose SHA-256 matches the returned digest.
Candidates are limited to 16 MiB. Use --anchor to require a trusted ledger
checkpoint. No particular agent platform is needed.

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

The adapter compares the complete ledger digest before and after each worker
call, even without a checkpoint. Any change, including legitimate concurrent
writes, blocks the task and requires a fresh session. This detects changes
but does not repair a damaged ledger or prevent a worker from restoring the
original bytes before inspection.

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
