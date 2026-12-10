# Security Policy

`lesson-gate` is a deterministic mistake ledger for AI agents. It records a
mistake, attaches an executable check to it, and counts the lesson as learned
only when that check exits 0 on the good fixture and exactly 1 on the bad
fixture.

That design means the tool deliberately executes code: `verify`, `gate` and
`guard` run the promoted checker, and `run` and `guard` execute a
caller-supplied host command. This page states what the tool actually does with
that power, how to report a problem privately, and which versions receive fixes.

## Reporting a vulnerability

**Use GitHub's private vulnerability reporting.** It opens a private thread
between you and the maintainer, and nothing becomes public until an advisory is
published.

<https://github.com/Furox-Art/lesson-gate/security/advisories/new>

Do not open a public issue for a suspected vulnerability — that publishes a
timeline for an unfixed problem. If private reporting is unavailable to you,
open a regular issue that asks for a private channel and contains no exploit
details.

Please include, when available:

- the version and the registry you installed from (npm, PyPI, or a local
  checkout of `main`);
- the entry point you used (`lesson-gate`, `lesson_gate`, `python -m
  lesson_gate`, the npm launcher, `skill/scripts/lesson_gate.py`,
  `skill/scripts/lesson_gate.cjs`, or `skill/scripts/lesson_agent.py`);
- operating system, Python version, and Node version when the launcher is
  involved;
- whether verification ran in the default Bubblewrap sandbox, with
  `--trusted-execution`, or with `--dry-run`;
- a minimal reproduction: the exact command, the relevant `events.jsonl`
  records, and the exit code (0, 1 or 2);
- what an attacker gains and what access they need in order to do it.

The ledger is plain text. Do not paste tokens, passwords, private URLs or
private paths; replace them with placeholders.

## What to expect

Reports are handled in the private advisory thread. No response-time or
fix-time SLA is offered. Please allow time for review and avoid public
disclosure until a fix or mitigation has been agreed. There is no PGP key for
this project, so reports are not encrypted beyond HTTPS to GitHub; say so if
that matters and an encrypted channel will be arranged.

## Supported versions

| Version | Where it is published | Supported |
| --- | --- | --- |
| `0.6.2` | npm and PyPI (current release) | Yes |
| `0.6.1` | npm and PyPI | No — superseded by `0.6.2` |
| `0.6.0` | npm and PyPI | No — superseded by `0.6.1` |
| `0.0.0-stage` | npm only | No |

Security fixes target the current release. Reproduce a report against `0.6.2`
or against `main` before submitting it.

Releases are tagged (`v0.6.2` is the current tag) but no GitHub Releases are
published. The version of record is the `version` field in
`python/pyproject.toml` and `npm/package.json`, which must match the `VERSION`
constant in each of the three standalone copies of the CLI
(`npm/bin/lesson_gate.py`, `skill/scripts/lesson_gate.py`,
`python/src/lesson_gate/cli.py`) and `__version__` in
`python/src/lesson_gate/__init__.py`.

`main` and `master` pushes and every pull request are exercised by CI
(`.github/workflows/ci.yml`): unit tests on
Python 3.11, 3.12 and 3.13, and lint plus type-check on Python 3.12, all on
`ubuntu-latest`. Earlier published versions are not tested.

## Verifying an install

Both registries are published manually; `.github/workflows/` contains only
`ci.yml` and `help-wanted-label.yml`, and there is no release or publish
workflow. A published artifact therefore carries integrity data but no build
provenance — there is no attestation tying it to a commit in this repository.

| Mechanism | What it proves |
| --- | --- |
| npm `dist.integrity` | The bytes you received are the bytes that were published. Integrity only. |
| npm `dist.signatures` | The **registry** signed the packument entry. A transport signature, not build provenance. |
| PyPI `digests.sha256` | The bytes you received are the bytes that were published. Integrity only. |

```bash
npm view lesson-gate dist.integrity
npm view lesson-gate dist.signatures
```

PyPI publishes the `sha256` digest of every file on the release page at
<https://pypi.org/project/lesson-gate/0.6.2/>; the wheel and sdist digests are
also served by the JSON API at
<https://pypi.org/pypi/lesson-gate/0.6.2/json>.

## Security model

What the tool executes, and under which constraints:

- **Checker execution.** A promoted check is a command string that must resolve
  to exactly three POSIX-split tokens — interpreter, checker file, fixture — and
  the interpreter must be the same one running the CLI. `verify` snapshots the
  checker and the current fixture into a temporary directory and runs
  `[sys.executable, "-I", checker, fixture]`. The recorded command string is
  parsed for paths, not passed to a shell.
- **Default sandbox.** On Linux, verification runs under Bubblewrap
  (`bwrap --unshare-all --die-with-parent --new-session --clearenv`) with a
  read-only system runtime, a tmpfs `/tmp`, `HOME=/tmp`, a fixed `PATH`, and
  read-only binds of only the checker and the current fixture. It fails closed:
  if `bwrap` is missing, the platform is not Linux, or the interpreter is not
  under a supported runtime path, the check is reported as unrunnable rather
  than run unsandboxed.
- **`--trusted-execution`.** An explicit opt-out that runs the checker with the
  caller's full environment and working directory. It is not a sandbox and is
  documented for reviewed, trusted code only.
- **Host commands.** `run` and `guard` execute the command you pass with
  `subprocess.run(..., shell=False)`, outside the checker sandbox, with the
  permissions of the calling user. Only the nonsecret `--label` and the exit
  code are written to the ledger; arguments and output are not.
- **The ledger.** An append-only JSONL file (`events.jsonl`) in the store
  directory, defaulting to `~/.qoder/lesson-gate` and overridable with `--store`
  or `LESSON_GATE_HOME`. Writers take an exclusive lock (`fcntl` on POSIX,
  `msvcrt` on Windows). It is plain text and is **not** cryptographically
  authenticated: anyone with write access can forge consistent records.
- **Interpreter selection.** The Node launcher (`skill/scripts/lesson_gate.cjs`
  and the published `npm/bin/lesson-gate.js`) picks the first interpreter
  reporting Python 3.11+ from `LESSON_GATE_PYTHON`, then `py -3` on Windows,
  then the newest per-user Python under
  `%LOCALAPPDATA%\Programs\Python\Python3xx\python.exe` on Windows, then
  `python3` / `python` on `PATH`.
- **Dependencies.** The Python distribution has no runtime dependencies beyond
  the standard library, and the npm package declares no dependencies. Lint and
  type-check tooling (`ruff`, `mypy`) is installed by CI only and is never
  shipped.

## In scope

- **Sandbox escape or silent unsandboxed execution.** A checker that reaches the
  host network, host home, or host filesystem during default verification; a
  path where verification runs unsandboxed when the sandbox is unavailable
  instead of failing closed; or a sandbox that binds more of the host than the
  checker and the current fixture.
- **Proof or status forgery.** A ledger, proof or control hash that lets an
  unverified, stale, or changed check count as `verified`; a proof that is not
  bound to the check event, the checker and fixture bytes, and the Python
  version; or an escaped recurrence that fails to invalidate an earlier proof.
- **Gate bypass.** Any way for `preflight`, `gate --phase start`, `gate --phase
  delivery`, or `guard` to report success (exit 0) while a matched lesson is
  unverified, while an output-target control has not checked the staged
  artifact, or while a recorded check failed or could not run.
- **Command execution outside the documented contract.** `run` or `guard`
  executing something other than the argv the caller passed, shell
  interpretation of checker or host command strings, or the checker running with
  an interpreter other than the one running the CLI.
- **Ledger handling.** Writes outside the resolved store directory, a corrupt or
  truncated ledger being silently repaired by an append, lock behaviour that
  lets cooperating writers interleave records, or a `--dry-run` invocation that
  writes bytes.
- **Secret leakage into the ledger.** Anything that causes command arguments,
  command output, environment values, or file contents to be recorded when the
  documented behaviour is to store only the label and the exit code.
- **Launcher interpreter selection.** The Node launcher running an interpreter
  other than the one its documented search order resolves.
- **Supply chain.** A published npm or PyPI artifact whose contents do not match
  this repository at the same version, including the three standalone copies of
  the CLI drifting apart, or an installed skill whose `SKILL.md` and references
  differ from the repository.

## Out of scope

- **Not a sandbox for host commands.** `run` and `guard` run the command you
  give them with your own permissions, outside the checker sandbox. That is the
  documented design.
- **`--trusted-execution`.** Using it on a non-Linux host, or on a checker or
  ledger you have not reviewed, is the documented behaviour of an explicit
  opt-out, not a vulnerability.
- **A forged ledger by a local writer.** The ledger is not cryptographically
  authenticated and file locking coordinates local cooperating processes only.
  Anyone who can write the store can forge consistent records.
- **Semantic correctness.** Whether a checker actually measures the lesson, and
  whether an agent will stop repeating a mistake, cannot be established by the
  protocol. A reviewer must judge that.
- **Host agent behaviour.** Prompt injection, tool misuse, or any other
  behaviour of the agent or host that invokes lesson-gate belongs to that host.
- **Dependency CVEs.** The Python distribution is standard library only and the
  npm package declares no dependencies. Dev tooling pinned in `ci.yml` is not
  shipped.
- **Findings that require control of the local OS account**, the Python
  environment, or the store directory itself.
- **The ledger containing secrets you put there.** `expected`, `actual` and
  `evidence` are plain text; keeping tokens and private URLs out of them is the
  caller's responsibility.
