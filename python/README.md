# lesson-gate

Deterministic mistake ledger for AI agents. A mistake is recorded once; it counts as learned only when an executable check proves it: the positive command exits 0 and the negative fixture exits exactly 1. Status never depends on a model's claim.

This is the official Python distribution of [Furox-Art/lesson-gate](https://github.com/Furox-Art/lesson-gate) v0.6.0. It has no runtime dependencies beyond the Python 3.11+ standard library.

## Install

```bash
pip install lesson-gate
lesson-gate --version
```

Both `lesson-gate` and `lesson_gate` console commands are installed. `python -m lesson_gate` works as well.

## Usage

```bash
lesson-gate stats --json
lesson-gate preflight --limit 0
lesson-gate export
lesson-gate --help
```

## Documentation

Full command reference, ledger schema and host-integration guidance: <https://github.com/Furox-Art/lesson-gate#readme>

## License

MIT. See [LICENSE](LICENSE).
