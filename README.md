# lesson-gate

Deterministic mistake ledger for AI agents. A mistake is recorded once; it counts as learned only when an executable check proves it: the positive command exits 0 and the negative fixture exits non-zero. Status never depends on a model's claim.

## Status model

| status | meaning | produced by |
|---|---|---|
| `open` | recorded, no control | `add` |
| `promoted` | a check exists, not proven | `promote` |
| `verified` | positive exits 0, negative exits non-zero, proof recorded after the latest check | `verify --record` |

Only `verified` counts as learned. `preflight` exits 1 while any matched lesson is not verified. A proof older than the latest check is stale and does not count.

## Requirements

- Python 3.11 or newer, standard library only.
- Node 18 or newer when using the launcher that locates Python.

No network access and no third-party packages.

## Install the skill

The skill lives in `skill/`. Copy it into the agent's skills directory:

```sh
mkdir -p ~/.qoder/skills/lesson-gate
cp -r skill/. ~/.qoder/skills/lesson-gate/
```

Windows PowerShell:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.qoder\skills" | Out-Null
Copy-Item -Recurse skill "$env:USERPROFILE\.qoder\skills\lesson-gate"
```

## Quick start

```sh
GATE="node skill/scripts/lesson_gate.cjs"   # or: python3 skill/scripts/lesson_gate.py

$GATE add --scope user:global --trigger correction --category unverified_claim \
  --expected "versions checked against the registry before writing" \
  --actual "body claimed 1.14.2 while the registry had 1.14.3" \
  --evidence "draft v3" --keywords version,registry
# add id=<sha256> status=open

$GATE promote <id> \
  --positive "python tools/check_versions.py" \
  --negative "python fixtures/check_versions_bad.py"
# promote id=<sha256> status=promoted

$GATE verify --record
# PASS id=<sha256> positive=0 negative=1

$GATE preflight --text "write release notes" --scope user:global
$GATE stats
$GATE export --format agents
```

The ledger defaults to `~/.qoder/lesson-gate`. Override it with `--store DIR` or `LESSON_GATE_HOME`.

## Commands

| command | purpose |
|---|---|
| `add --scope K:V --trigger T --category C --expected E --actual A [--evidence X] [--keywords a,b]` | record a lesson; identical content records a repeat |
| `promote ID --positive CMD --negative CMD [--cwd DIR]` | attach an executable check |
| `verify [--record] [--timeout 120]` | run every check; exit 1 on a failing or unrunnable check |
| `preflight [--text T] [--scope K:V] [--limit N] [--allow-unverified]` | print applicable rules; exit 1 on matched unverified debt |
| `stats [--json]` | counts, recurrence, open debt |
| `export [--include-open]` | verified rules, timestamps excluded |

Scopes are `user:global`, `project:NAME`, or `repo:OWNER/NAME`. Commands are split POSIX-style and run with `shell=False`, so use forward slashes in paths on Windows.

## Exit codes

| code | meaning |
|---|---|
| 0 | success; for `verify` every check passed |
| 1 | `verify` had a failing or unrunnable check; `preflight` found unverified matched lessons |
| 2 | invalid input, corrupt ledger, or missing interpreter |

## Determinism

- Lesson ids are SHA-256 over scope, category, and normalized expected/actual. Key order and extra whitespace do not change them.
- The ledger is append-only JSONL with sorted keys and LF endings.
- `export` omits timestamps and is byte-identical across runs and `PYTHONHASHSEED` values.
- A corrupt or unreadable ledger exits 2 and writes nothing.
- Every write path supports `--dry-run` and writes zero bytes.

## Repository layout

```
skill/
  SKILL.md                 agent instructions
  scripts/lesson_gate.py   CLI, Python 3.11+, stdlib only
  scripts/lesson_gate.cjs  Node launcher that locates Python 3.11+
  references/schema.json   event schema for the JSONL ledger
  references/hooks.md      pre-commit and GitHub Actions snippets
tests/                     unittest suite
```

Run the tests:

```sh
python -m unittest discover -s tests -v
```

## Limits

- A skill cannot retrain a model and cannot run as a daemon. Capture is automatic per turn plus the optional commit/CI gate.
- A check covers only the failure it encodes. A different variant is a new lesson.
- Lessons without a check stay `open`; `stats` shows that debt.
- The ledger is plain text. Do not put tokens, passwords, or private URLs in it.

## License

MIT. See `LICENSE`.
