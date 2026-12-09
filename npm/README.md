# lesson-gate (npm)

[![npm version](https://img.shields.io/npm/v/lesson-gate.svg)](https://www.npmjs.com/package/lesson-gate)
[![PyPI version](https://img.shields.io/pypi/v/lesson-gate.svg)](https://pypi.org/project/lesson-gate/)

Deterministic mistake ledger for AI agents. A mistake is recorded once; it counts as learned only when an executable check proves it: the positive command exits 0 and the negative fixture exits exactly 1. Status never depends on a model's claim.

This npm package is a thin launcher for the [upstream Python implementation](https://github.com/Furox-Art/lesson-gate). It bundles `lesson_gate.py` (v0.6.2) and runs it with a locally installed Python interpreter. No npm dependencies are required.

## Requirements

- **Python 3.11 or newer** (standard library only)
- Node.js 18 or newer (for the launcher)

## Install

```bash
npm install -g lesson-gate
lesson-gate --version
```

## Usage

```bash
lesson-gate stats --json
lesson-gate preflight --limit 0
lesson-gate export
lesson-gate --help
```

The launcher checks `LESSON_GATE_PYTHON`, `py -3` on Windows, per-user Python installs under `%LOCALAPPDATA%\Programs\Python\Python3xx\python.exe` (newest first) on Windows, then `python3`/`python` on `PATH`, and uses the first interpreter reporting Python 3.11+. Set `LESSON_GATE_PYTHON` to select a specific interpreter.

All ledger behavior, environment variables and command documentation are the same as upstream; see the [repository README](https://github.com/Furox-Art/lesson-gate#readme).

## License

MIT. See [LICENSE](LICENSE).
