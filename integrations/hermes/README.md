# Hermes Agent integration

A small optional Hermes plugin using the platform-independent Lesson-Gate engine.
It does not replace Hermes memory or skills. The trusted host must review and
enable it.

## Install (manual, no automatic changes to the host)

1. Clone this repository. Set LESSON_GATE_ROOT to its absolute path,
   LESSON_GATE_HOME to a dedicated absolute ledger directory, and
   LESSON_GATE_SCOPES to a JSON array such as ["project:hermes"].
   Optionally set LESSON_GATE_PYTHON to the Python executable used for learning
   and verification. The same interpreter must be used consistently.
2. Copy this directory as lesson-gate under the active Hermes profile's
   plugins directory. Enable the lesson-gate plugin using Hermes' plugin
   management interface and restart the host with those environment variables.
3. Use a Hermes version whose Python plugin API supports
   transform_llm_output with hold_stream=True. Disable separate reasoning,
   tool-progress and other channels that bypass final-answer transformation
   if they must not expose unreviewed content.

Refer to the official documentation:
- https://hermes-agent.nousresearch.com/docs/user-guide/features/hooks
- https://hermes-agent.nousresearch.com/docs/developer-guide/plugins

## Behavior

Before inference, applicable stored rules are injected as context. Explicit tool
errors are recorded without raw tool arguments or output. Before delivery,
the candidate is independently checked against the persistent ledger. An
unverified lesson, failed control, timeout or adapter error replaces the
candidate with a withheld notice. The plugin requests held streaming.

Record structured corrections via the trusted host, for example:

    python3 "$LESSON_GATE_ROOT/skill/scripts/lesson_agent.py" learn --scope project:hermes --expected "No TODO" --actual "TODO appeared" --rule forbid --value TODO

Use the same store (LESSON_GATE_HOME) and interpreter. Open lessons require
manual control promotion/verification; the gate intentionally blocks delivery
until remediation. A blocked candidate can be corrected and retried in a new
turn. The generic lesson_agent.py task adapter supports bounded automatic
candidate retries; the Hermes plugin does not initiate new model calls itself.

## Limits

This is an optional plugin, not an unbypassable host security boundary.
Hermes plugin callbacks can be skipped or disabled; another transform may
take priority, and tool side effects are outside final-answer validation.
Keep the ledger and configuration under trusted host permissions.
No natural-language correction classifier is implied. Only explicit tool
errors and corrections supplied through the host are recorded.
Linux Bubblewrap is required for executable check verification.

The adapter is tested against the documented hook contract, not a running
Hermes installation. Do not claim full runtime compatibility until tested
with your installed Hermes version and actual delivery surfaces.
