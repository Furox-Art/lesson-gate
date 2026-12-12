# lesson-gate

Deterministic mistake ledger for AI agents. A mistake is recorded once; it counts as learned only when an executable check proves it: the same Python checker exits 0 on the good fixture and exactly 1 on the bad fixture. Status never depends on a model's claim.

[![npm version](https://img.shields.io/npm/v/lesson-gate.svg)](https://www.npmjs.com/package/lesson-gate)
[![PyPI version](https://img.shields.io/pypi/v/lesson-gate.svg)](https://pypi.org/project/lesson-gate/)
[![tests](https://github.com/Furox-Art/lesson-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/Furox-Art/lesson-gate/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## Install

Version **0.6.2** is available from both registries:

```bash
npm install -g lesson-gate        # requires Python 3.11+ locally
pip install lesson-gate           # pure Python, standard library only
```

Both commands provide `lesson-gate`; the PyPI package also provides `lesson_gate` and `python -m lesson_gate`.

## Active learning loop (0.3.0)

A host can enforce the following lifecycle instead of relying on the agent to remember to call the skill.

1. Run **gate --phase start** before a task. It re-verifies all applicable controls and blocks unresolved lessons, regardless of keywords.
2. Capture corrections with **add**, or report an already known lesson ID with **recur**. Escaped recurrences invalidate the earlier proof and require a revised control.
3. Repair the problem, promote a revised checker and fixtures, and verify. Repair work can use the lower-level **run** wrapper without the start gate.
4. Stage the result and call **gate --phase delivery --artifact FILE**. Controls promoted with **--target output** check the actual staged bytes, not just their good/bad fixtures.
5. Release the result only after exit 0. A rejected output is recorded as a blocked attempt when the checker itself reports failure (an unrunnable checker fails closed without recording one); corrected output may be retried without changing a working checker.

For an executable host task, **guard** runs the start gate, captures nonzero exits, stages stdout, and releases it only after the delivery gate passes.

```sh
python3 skill/scripts/lesson_gate.py guard --scope project:demo --label answer -- python3 generate_answer.py
```

For chat hosts and file-producing agents, implement the event and delivery contract in [host integration](skill/references/host-integration.md). The CLI cannot intercept a host that never invokes it. This is external behavioral adaptation, not model-weight training.

## General-purpose learning engine (0.6.0)

The platform-neutral adapter now supports nine declarative control types,
revision of an existing lesson by ID, ranked suggestions for related
corrections, and a standalone JSON delivery audit with an output digest.
Promoted checker and fixture bytes are pinned to their recorded hashes.
The candidate-worker loop rejects ledger changes during generation even
without a configured checkpoint. See the [agent adapter](skill/references/agent-adapter.md).

These are host-enforced controls. Similarity suggestions are lexical, not
automatic semantic merging, and a trusted host must approve revisions and
protect the ledger from direct writes.

## Agent integrations (0.5.0)

Lesson-Gate is an independent mistake-prevention and verification engine, not
a replacement agent. The generic candidate-worker adapter is platform-neutral.
The optional [Hermes integration](integrations/hermes/README.md) connects
persistent recall, explicit tool-error capture, and final-answer verification
to the documented Hermes plugin hooks, requesting held streaming.
It has contract tests; actual Hermes runtime deployment still needs validation.

## Persistent agent adapter (0.4.0)

The host can use the platform-neutral `skill/scripts/lesson_agent.py` adapter
for structured correction capture, automatic declarative controls, ranked
persistent recall, bounded candidate repair, and optional trusted checkpoints.
See [agent adapter](skill/references/agent-adapter.md) for the executable protocol.

The host must supply the candidate-generation worker and enforce the delivery
boundary. The adapter does not install or intercept a particular chat product.
Arbitrary natural-language corrections remain open until an appropriate control
is provided. Recall ranks lexical similarity; it does not automatically merge
different lessons.

## Status model

| status | meaning | produced by |
|---|---|---|
| `open` | recorded, no control | `add` |
| `promoted` | a check exists, not proven | `promote` |
| `verified` | positive exits 0, negative exits 1, content-bound proof recorded after the latest check | `verify` |

Only `verified` counts as learned by the protocol. An escaped recurrence invalidates that status even if the old checker still passes. `preflight` exits 1 while any matched lesson is not verified. A proof older than the latest check, missing its content hash, or referring to changed checker/fixture bytes is stale and does not count.

## Requirements

- Python 3.11 or newer, standard library only.
- Node 18 or newer when using the launcher that locates Python.

No third-party Python packages. Default verification requires Linux and Bubblewrap (bwrap); network and host home are isolated during checks.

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
  --positive "python tools/check_versions.py fixtures/good.json" \
  --negative "python tools/check_versions.py fixtures/bad.json"
# promote id=<sha256> status=promoted

$GATE verify
# PASS id=<sha256> positive=0 negative=1 (on Linux with bwrap; Windows is
# fail-closed by default — pass --trusted-execution there, see above)

$GATE preflight --text "write release notes" --scope user:global
$GATE stats
$GATE export --format agents
```

The ledger defaults to `~/.qoder/lesson-gate`. Override it with `--store DIR` or `LESSON_GATE_HOME`.

## Commands

| command | purpose |
|---|---|
| `add --scope K:V --trigger T --category C --expected E --actual A [--evidence X] [--keywords a,b] [--dry-run]` | record a lesson; identical content records a repeat |
| `promote ID --positive CMD --negative CMD [--cwd DIR] [--target fixture\|output] [--dry-run]` | attach an executable check |
| `verify [--scope K:V ...] [--timeout N] [--record] [--trusted-execution] [--dry-run]` | run and record every check; exit 1 on a failing or unrunnable check |
| `preflight [--text T] [--scope K:V ...] [--limit N] [--allow-unverified]` | print applicable rules; exit 1 on matched unverified debt |
| `gate --phase PHASE [--scope K:V ...] [--timeout N] [--artifact FILE] [--trusted-execution]` | reverify and enforce all applicable lessons at a task boundary; exit 1 when blocked |
| `guard --scope K:V [--also-scope K:V] --label LABEL [--trigger command_failure\|ci_failure] [--timeout N] [--trusted-execution] -- COMMAND ...` | gate a host task and hold stdout until delivery passes |
| `recur ID [--dry-run]` | record an escaped recurrence and require a revised control |
| `run --scope K:V --label LABEL [--trigger command_failure\|ci_failure] [--timeout N] -- COMMAND ...` | execute an authorized command and capture failure |
| `stats [--json]` | counts, recurrence, open debt |
| `export [--format agents\|json] [--include-open]` | verified rules, timestamps excluded; `json` emits one deterministic JSON object |

Scopes are `user:global`, `project:NAME`, or `repo:OWNER/NAME` (only the kind
before `:` is validated; the value after it is free-form). Checker command strings are split POSIX-style. Use the same Python interpreter as the CLI, a self-contained checker file, and one fixture argument. Use forward slashes on Windows. All commands accept `--store DIR` to override the ledger directory (in the main CLI it comes after the subcommand; in `lesson_agent.py` it comes before).

`skill/scripts/lesson_agent.py` is the separate host-owned persistent adapter; it takes `--store DIR [--timeout N]` plus one of `learn`, `revise`, `suggest`, `audit`, `recall`, `task`, or `checkpoint`. See `skill/references/agent-adapter.md`.

## Exit codes

| code | meaning |
|---|---|
| 0 | success; for `verify` every check passed |
| 1 | `verify` had a failing or unrunnable check; `preflight` found unverified matched lessons; `gate`/`guard` blocked at a task boundary |
| 2 | invalid input, corrupt ledger, or missing interpreter |

`run` and `guard` pass through the host command's own exit code (for example
3, or 124 on timeout and 127 when the command is not found), so a host exit
of 2 is indistinguishable from lesson-gate's own usage error in those two
commands.

## Determinism

- Lesson ids are SHA-256 over scope, category, and normalized expected/actual. Key order and extra whitespace do not change them.
- The ledger is append-only JSONL with sorted keys and LF endings. Local writers use an exclusive lock.
- `export` omits timestamps and is byte-identical across runs and `PYTHONHASHSEED` values.
- A corrupt or unreadable ledger exits 2 and writes nothing, including when its final record lacks an LF terminator; it is never silently repaired by an append.
- Ledger commands add, promote, verify and recur support `--dry-run`, which writes zero bytes.

## Repository layout

```
pyproject.toml             repository-level ruff and mypy configuration (no build target)
integrations/
  hermes/README.md         optional Hermes plugin install and behaviour notes
  hermes/__init__.py       Hermes plugin adapter: hook registration and callbacks
  hermes/plugin.yaml       Hermes plugin manifest
npm/                       npm wrapper: lesson-gate launcher running the bundled lesson_gate.py
python/                    PyPI distribution source (setuptools, src layout)
skill/
  SKILL.md                 agent instructions
  scripts/lesson_gate.py   CLI, Python 3.11+, stdlib only
  scripts/lesson_gate.cjs  Node launcher that locates Python 3.11+
  scripts/lesson_agent.py  platform-neutral persistent agent adapter
  references/schema.json   event schema for the JSONL ledger
  references/hooks.md      pre-commit and GitHub Actions snippets
  references/agent-adapter.md     executable protocol of the persistent agent adapter
  references/host-integration.md  host integration contract for chat and file hosts
tests/                     unittest suite
```

Run the tests:

```sh
python -m unittest discover -s tests -v
```

Run the same lint and type checks as CI (pinned versions in `CONTRIBUTING.md`):

```sh
python -m ruff check .
python -m mypy
python -m mypy --platform win32
```

See `CONTRIBUTING.md` for the pinned tool versions and the CLI smoke test.

## Releasing

Both registries are published manually; `.github/workflows/` contains only
`ci.yml` and `help-wanted-label.yml`, and there is no release script. Follow
these steps in lockstep so the
npm wrapper and the PyPI package stay on the same version:

1. Bump `version` in `python/pyproject.toml` and `npm/package.json` to the same
   value, keep the version strings in this README, `python/README.md`,
   `npm/README.md`, `SECURITY.md`'s supported table and the issue-template
   placeholders current, sync `CITATION.cff`, and set `VERSION` in all three CLI copies
   (`python/src/lesson_gate/cli.py`, `skill/scripts/lesson_gate.py`,
   `npm/bin/lesson_gate.py`) plus `__version__` in
   `python/src/lesson_gate/__init__.py` to the same value, otherwise
   `--version` keeps reporting the old version.
2. Run the test suite (`python -m unittest discover -s tests -v`) and commit.
3. With `build` and `twine` installed, build and upload the Python distribution
   from `python/`:

   ```sh
   cd python
   python -m build
   python -m twine upload dist/*
   ```

4. Publish the npm wrapper from `npm/`:

   ```sh
   cd npm
   npm publish
   ```

Other than `ci.yml` there is no release automation or publish workflow in
this repository (a manual `git tag v<version>` still marks each release);
verify a version on each registry after uploading
rather than assuming it.

## Verification and trust boundaries

- A promoted check must use the same Python interpreter and checker script for both cases, with distinct good/bad files. The checker must be self-contained and use the standard library. Return 0 for acceptance, 1 for intentional rejection; crashes, missing inputs and other exit codes fail verification.
- By default, verification runs in Bubblewrap on Linux using an isolated network, a cleared environment, read-only system runtime and only snapshots of the checker and current fixture. It fails closed if the sandbox is unavailable. Other platforms can use the explicit `--trusted-execution` option **only for reviewed, trusted code**; this is not a sandbox.
- Every real verify writes a proof (including failure); `--record` is accepted for compatibility. A proof is tied to the check event, checker and fixture bytes, and Python version. Old unhashed proofs become unverified until rechecked. Check paths are local to the environment; re-promote with valid paths on another machine.
- Runtime validation checks event fields, IDs, event order and proof consistency. The local ledger is not cryptographically authenticated: anyone with write access can forge consistent records. File locking coordinates local cooperating processes, not distributed writers.
- A human or trusted host must review whether the checker actually measures the lesson. The protocol cannot establish semantic correctness or prove that the agent will never repeat a mistake.

## Host integration

Wrap explicitly authorized host commands to capture their nonzero exits without relying on the agent to remember:

```sh
python3 skill/scripts/lesson_gate.py run --scope project:demo --label build -- python3 build.py
```

The wrapper preserves the command exit code and records only the supplied nonsecret label and exit status, not arguments or output. It executes the caller-supplied host command outside the checker sandbox; use only authorized commands. CI can pass `--trigger ci_failure`. Correction and self-audit events still require a host adapter invoking add. Without such hooks the skill does not monitor the host automatically. Omit scope in preflight to include all scopes, or repeat --scope for applicable project/repo scopes. Multiword keywords match contiguous token phrases.

## Limits

- A skill cannot retrain a model and cannot run as a daemon. Host integrations must invoke capture; the run wrapper records nonzero host-command exits automatically. User corrections and self-audits require host events or an agent call.
- A check covers only the failure it encodes. A different variant is a new lesson.
- Lessons without a check stay `open`; `stats` shows that debt.
- The ledger is plain text. Do not put tokens, passwords, or private URLs in it.

## License and citation

MIT. See `LICENSE`. Cite this software using [CITATION.cff](CITATION.cff).
See also [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
