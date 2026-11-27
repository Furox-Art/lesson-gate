# Hooks

Two commands drive every gate: `preflight` before work starts, `verify` before commit or CI. `verify` exits 1 when any check fails or cannot run, so it can be used directly as a gate.

The examples assume the personal ledger at `~/.qoder/lesson-gate` and a POSIX shell. On Windows, replace the `python3` command with the Node launcher and a forward-slash path:

```sh
node "$USERPROFILE/.qoder/skills/lesson-gate/scripts/lesson_gate.cjs" verify
```

## Ledger availability

A gate can only verify checks it can read. Default verification requires Linux Bubblewrap with usable user namespaces. Verification writes proof events; keep the ledger writable, and do not assume these writes are staged. A missing ledger means no checks; strict CI should explicitly require its ledger. Choose one model:

- **Repository ledger.** Commit a `.lesson-gate/events.jsonl` and export `LESSON_GATE_HOME=<repo>/.lesson-gate` before every gate command. Reproducible only when checker and fixture paths and interpreter are valid in that environment; re-promote as necessary.
- **Personal ledger.** Keep it at `~/.qoder/lesson-gate` for local hooks only; CI sees nothing unless the ledger is restored from a cache or artifact.

Only commit a ledger that contains no secrets. `expected`, `actual`, and `evidence` are plain text.

## Git pre-commit

Save as `.git/hooks/pre-commit` and run `chmod +x .git/hooks/pre-commit`.

Minimal gate: block the commit when a recorded check regresses.

```sh
#!/bin/sh
set -e
python3 "$HOME/.qoder/skills/lesson-gate/scripts/lesson_gate.py" verify
```

Strict gate: also block while any repository-scoped lesson is unverified. Note that user-scoped lessons are always included, so this blocks until that debt is verified or removed.

```sh
#!/bin/sh
set -e
GATE="$HOME/.qoder/skills/lesson-gate/scripts/lesson_gate.py"
python3 "$GATE" verify
python3 "$GATE" preflight --scope "repo:OWNER/NAME" --limit 0
```

The pre-commit hook runs with the environment Git was started in. If the checks need a virtualenv, pin the interpreter in the script instead of relying on `PATH`.

## GitHub Actions

```yaml
name: lesson-gate

on:
  push:
  pull_request:

permissions:
  contents: read

jobs:
  lessons:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5
        with:
          python-version: "3.12"
      - name: Install Bubblewrap
        run: sudo apt-get update && sudo apt-get install -y bubblewrap
      - name: Verify recorded checks
        env:
          LESSON_GATE_HOME: ${{ github.workspace }}/.lesson-gate
        run: |
          test -f "$LESSON_GATE_HOME/events.jsonl"
          python3 skill/scripts/lesson_gate.py verify
          python3 skill/scripts/lesson_gate.py preflight --limit 0
```

`verify` runs the recorded commands in the job environment. Install anything those commands need before this step; a missing program is a FAIL, never a skip.

For automatic command failure capture, invoke the CLI run wrapper in the host or CI job. Example:

```sh
python3 skill/scripts/lesson_gate.py run --scope repo:OWNER/NAME --trigger ci_failure --label tests -- python3 -m unittest discover -s tests -v
```

Never run an unreviewed PR ledger or checker with --trusted-execution. No sandbox fallback is automatic.
