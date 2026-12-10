# Contributing

`lesson-gate` is a deterministic mistake ledger for AI agents: a lesson counts
as learned only when an executable check proves it. The project is small and
maintained by one person, so a concrete reproduction or a pull request is worth
far more than a description of a problem.

## Requirements

- **Python 3.11 or newer.** The CLI and the distribution use the standard
  library only; there are no third-party Python dependencies to install.
- **Node 18 or newer** only if you work on the launcher
  (`skill/scripts/lesson_gate.cjs`, `npm/bin/lesson-gate.js`). The test suite
  does not need Node.
- **Linux with Bubblewrap (`bwrap`)** if you want `verify` to run checks in the
  default sandbox. Without it, verification fails closed and only
  `--trusted-execution` runs a checker.

No install step is needed to run the tests: `tests/` imports `lesson_gate` from
`skill/scripts/` and drives the CLI as a subprocess.

## Setup

```sh
git clone https://github.com/Furox-Art/lesson-gate.git
cd lesson-gate
```

## Run the tests

The suite is `unittest`, discovered from `tests/`:

```sh
python -m unittest discover -s tests -v
```

CI runs exactly that command twice, once per hash seed, because `export` must be
byte-identical across `PYTHONHASHSEED` values:

```sh
PYTHONHASHSEED=0 python -m unittest discover -s tests -v
PYTHONHASHSEED=12345 python -m unittest discover -s tests -v
```

## Lint and type-check

CI pins the linters so a new release cannot turn a green branch red. Install the
same versions and run the same commands:

```sh
python -m pip install --upgrade pip
python -m pip install "ruff==0.17.6" "mypy==2.4.1"
python -m ruff check .
python -m mypy
python -m mypy --platform win32
```

Configuration lives in the repository-root `pyproject.toml`: ruff targets
`py311` with its default rule set, and mypy runs `strict = true` over
`integrations`, `npm/bin`, `python/src`, `skill/scripts` and `tests`. That file
deliberately carries no `[build-system]` or `[project]` table — the
distributable manifest is `python/pyproject.toml`.

`python -m mypy --platform win32` is not optional: the CLI selects its ledger
lock with `sys.platform`, so the default run analyses the POSIX `fcntl` branch
and the `--platform win32` run analyses the Windows `msvcrt` branch. Without it
the Windows branch is never type-checked.

## CLI smoke test

CI also exercises the CLI end to end against a throwaway ledger:

```sh
export LESSON_GATE_HOME="$PWD/.smoke-ledger"
python skill/scripts/lesson_gate.py --version
python skill/scripts/lesson_gate.py add \
  --scope user:global \
  --trigger self_audit \
  --category other \
  --expected "cli smoke passes" \
  --actual "smoke has not run yet" \
  --keywords smoke \
  --dry-run
python skill/scripts/lesson_gate.py preflight --limit 0
python skill/scripts/lesson_gate.py verify --dry-run
python skill/scripts/lesson_gate.py stats --json
python skill/scripts/lesson_gate.py export
```

Use `--dry-run` and a temporary `LESSON_GATE_HOME` when experimenting; the real
ledger defaults to `~/.qoder/lesson-gate` and is append-only.

## What CI runs

`.github/workflows/ci.yml` triggers on pushes to `main` and `master` and on
every pull request, with `permissions: contents: read`:

| Job | Runner | Python | Steps |
| --- | --- | --- | --- |
| `lint` | `ubuntu-latest` | 3.12 | `ruff check .`, `mypy`, `mypy --platform win32` |
| `test` | `ubuntu-latest` | 3.11, 3.12, 3.13 | unit tests at hash seed 0 and 12345, then the CLI smoke test |

`.github/workflows/help-wanted-label.yml` labels every newly opened issue
`help wanted` and `good first issue`, because no bot opens pull requests here.

## Repository layout

```
npm/                       npm wrapper: lesson-gate launcher running the bundled lesson_gate.py
python/                    PyPI distribution source (setuptools, src layout)
skill/
  SKILL.md                 agent instructions
  scripts/lesson_gate.py   CLI, Python 3.11+, stdlib only
  scripts/lesson_gate.cjs  Node launcher that locates Python 3.11+
  scripts/lesson_agent.py  platform-neutral persistent agent adapter
  references/schema.json   event schema for the JSONL ledger
  references/hooks.md      pre-commit and GitHub Actions snippets
  references/agent-adapter.md  agent adapter contract
  references/host-integration.md  host integration contract
integrations/hermes/       optional Hermes plugin adapter
tests/                     unittest suite
```

## Invariants a change must preserve

These are the properties the tool's claims rest on. A change that breaks one of
them will be declined even if it is otherwise correct.

- **Fail closed.** A check that cannot run is a FAIL, never a skip. If the
  Bubblewrap sandbox is unavailable, default verification must report the check
  as unrunnable rather than run it unsandboxed.
- **Exit codes stay contractual.** `0` success (for `verify`, every check
  passed), `1` a failing or unrunnable check or matched unverified debt, `2`
  invalid input, a corrupt ledger, or a missing interpreter.
- **Determinism.** The lesson id is a SHA-256 over scope, category and
  normalized expected/actual; `export` omits timestamps and must stay
  byte-identical across runs and hash seeds; the ledger is append-only JSONL
  with sorted keys and LF endings.
- **A corrupt ledger is never repaired silently.** An unreadable ledger exits 2
  and writes nothing, including when its final record lacks an LF terminator.
- **`--dry-run` writes zero bytes** for `add`, `promote`, `verify` and `recur`.
- **Standard library only.** No third-party Python dependency may be added to
  the CLI or to `python/pyproject.toml`.
- **The three CLI copies stay identical.** `npm/bin/lesson_gate.py`,
  `skill/scripts/lesson_gate.py` and `python/src/lesson_gate/cli.py` are
  standalone copies of the same file. Change all three together.
- **No secrets in the ledger.** `expected`, `actual` and `evidence` are plain
  text; the `run` wrapper records only the nonsecret label and the exit code,
  never arguments or output.
- **`--trusted-execution` stays explicit.** It is not a sandbox and must never
  become an automatic fallback.

## Documentation

`README.md`, `skill/SKILL.md` and `skill/references/` describe behaviour that
users rely on. If you change a command, a flag, an exit code or the status
model, update the docs in the same pull request.

## Releasing

Both registries are published manually; there is no release script and no
publish workflow. Keep the two distributions on the same version:

1. Bump `version` in `python/pyproject.toml` and `npm/package.json` to the same
   value, update the version strings in the root `README.md`,
   `python/README.md` and `npm/README.md`, `SECURITY.md`'s supported table
   and the issue-template placeholders, and set `VERSION` in all three CLI copies
   (`python/src/lesson_gate/cli.py`, `skill/scripts/lesson_gate.py`,
   `npm/bin/lesson_gate.py`) plus `__version__` in
   `python/src/lesson_gate/__init__.py` to the same value.
2. Run the test suite and commit.
3. With `build` and `twine` installed, publish from `python/`:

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

Verify the version on each registry after uploading rather than assuming it.

## Reporting

- **Security vulnerabilities:** use the private advisory route in
  [SECURITY.md](SECURITY.md). Do not open a public issue.
- **Code of conduct concerns:** see
  [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
- **Everything else:** open an issue with one of the templates in
  `.github/ISSUE_TEMPLATE/`.
