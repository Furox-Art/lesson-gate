"""Regression tests for boundary hardening (2026-12-09).

Confirmed escapes covered here: oversized/deep/huge-int ledger lines,
NUL-bearing checker tokens, oversized checker fixtures, unbounded
checker capture, uncapped timeouts reaching subprocess deadlines,
guard staging TOCTOU (released bytes must be the checked snapshot),
and deep worker/checkpoint JSON in the agent CLI.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))
import lesson_agent as la
import lesson_gate as lg

CLI = ROOT / "skill" / "scripts" / "lesson_gate.py"
AGENT = ROOT / "skill" / "scripts" / "lesson_agent.py"


def run_cli(*args: object, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)],
        check=False, capture_output=True, text=True, encoding="utf-8",
        timeout=timeout,
    )


class LedgerParsingBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"
        self.store.mkdir(parents=True)

    def _write_events(self, text: str) -> None:
        (self.store / "events.jsonl").write_text(text, encoding="utf-8")

    def test_huge_int_ledger_line_is_corrupt_not_traceback(self) -> None:
        self._write_events('{"v": ' + "1" * 5000 + '}\n')
        with self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)

    def test_deep_ledger_line_is_corrupt_not_traceback(self) -> None:
        self._write_events("[" * 100000 + "]" * 100000 + "\n")
        with self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)

    def test_lone_surrogate_is_corrupt_with_line_context(self) -> None:
        self._write_events('{"expected": "\\ud800"}\n')
        with self.assertRaises(lg.LedgerError) as cm:
            lg.load_events(self.store)
        self.assertIn("corrupt ledger at line 1", str(cm.exception))

    def test_oversized_ledger_line_is_corrupt(self) -> None:
        self._write_events('{"v": 2, "pad": "' + "x" * 500 + '"}\n')
        with mock.patch.object(lg, "_MAX_LEDGER_LINE_CHARS", 64), \
                self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)


class CheckerInputBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _check(self, positive: str, negative: str) -> dict[str, object]:
        return {"positive": positive, "negative": negative, "cwd": str(self.dir)}

    def test_nul_token_is_ledger_error_not_value_error(self) -> None:
        check = self._check("x\x00y chk good", "x\x00y chk bad")
        with self.assertRaises(lg.LedgerError):
            lg.check_inputs(check)

    def test_oversized_fixture_is_ledger_error(self) -> None:
        checker = self.dir / "chk.py"
        checker.write_text("import sys\n", encoding="utf-8")
        good = self.dir / "good.txt"
        good.write_text("good\n", encoding="utf-8")
        bad = self.dir / "bad.txt"
        bad.write_text("bad\n", encoding="utf-8")
        check = self._check(
            f"{sys.executable} {checker} {good}",
            f"{sys.executable} {checker} {bad}",
        )
        with mock.patch.object(lg, "_MAX_CHECK_FILE_BYTES", 4), \
                self.assertRaises(lg.LedgerError):
            lg.check_inputs(check)

    def test_run_checker_huge_timeout_fails_closed(self) -> None:
        code, message = lg.run_checker(
            [self.dir / "chk.py", self.dir / "fix"], 1, 10**400, True
        )
        self.assertIsNone(code)
        self.assertIn("timeout", message)

    def test_run_checker_spools_output_not_capture_output(self) -> None:
        calls: dict[str, object] = {}

        class FakeProcess:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                calls.update(kwargs)
                self._errlog = kwargs["stderr"]

            def wait(self, timeout: float | None = None) -> int:
                self._errlog.write(b"x" * 100000)
                return 1

            def kill(self) -> None:
                pass

            def poll(self) -> int | None:
                return 1

        checker = self.dir / "chk.py"
        checker.write_text("import sys\n", encoding="utf-8")
        fixture = self.dir / "fix.txt"
        fixture.write_text("data\n", encoding="utf-8")
        with mock.patch.object(subprocess, "Popen", FakeProcess):
            code, message = lg.run_checker([checker, fixture], 1, 10, True)
        self.assertEqual(code, 1)
        self.assertNotIn("capture_output", calls)
        self.assertLessEqual(len(message), 500)


class GuardAndRunBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"
        self.dir = Path(self.tmp.name)

    def test_run_timeout_is_enforced_and_recorded(self) -> None:
        started = time.monotonic()
        result = run_cli(
            "run", "--store", self.store, "--scope", "user:global",
            "--label", "sleeper", "--timeout", "1", "--",
            sys.executable, "-c", "import time; time.sleep(30)",
            timeout=30,
        )
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.returncode, 124)

    def test_guard_releases_checked_snapshot_not_live_file(self) -> None:
        base = run_cli(
            "add", "--store", self.store, "--scope", "user:global",
            "--trigger", "command_failure", "--category", "other",
            "--expected", "output is exactly good", "--actual", "output differed",
            "--evidence", "test", "--keywords", "output",
        )
        self.assertEqual(base.returncode, 0, base.stderr)
        lesson_id = json.loads((self.store / "events.jsonl").read_text().splitlines()[0])["id"]

        checker = self.dir / "out_check.py"
        checker.write_text(
            "import sys, time\n"
            "time.sleep(3)\n"
            "data = open(sys.argv[1], 'rb').read()\n"
            "sys.exit(0 if data == b'good\\n' else 1)\n",
            encoding="utf-8",
        )
        good = self.dir / "good.txt"
        good.write_text("good\n", encoding="utf-8", newline="\n")
        bad = self.dir / "bad.txt"
        bad.write_text("bad\n", encoding="utf-8", newline="\n")
        promoted = run_cli(
            "promote", "--store", self.store, lesson_id,
            "--positive", f"{sys.executable} {checker} {good}",
            "--negative", f"{sys.executable} {checker} {bad}",
            "--target", "output",
        )
        self.assertEqual(promoted.returncode, 0, promoted.stderr)

        host = self.dir / "host.py"
        host.write_text(
            "import subprocess, sys, time\n"
            "sys.stdout.buffer.write(b'good\\n'); sys.stdout.buffer.flush()\n"
            "subprocess.Popen([sys.executable, '-c',\n"
            "  'import time,sys; time.sleep(1.5); sys.stdout.write(chr(69)+chr(86)+chr(73)+chr(76)); sys.stdout.flush()'],\n"
            "  stdout=sys.stdout)\n",
            encoding="utf-8",
        )
        result = run_cli(
            "guard", "--store", self.store, "--scope", "user:global",
            "--label", "guarded", "--timeout", "30", "--trusted-execution",
            "--", sys.executable, str(host),
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.endswith("good\n"), result.stdout)
        self.assertNotIn("EVIL", result.stdout)


class AgentBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = self.dir / "store"
        self.store.mkdir(parents=True)

    def test_read_candidate_deep_json_is_ledger_error(self) -> None:
        path = self.dir / "response.json"
        path.write_bytes(b"[" * 60000 + b"]" * 60000)
        with self.assertRaises(lg.LedgerError):
            la.read_candidate(path)

    def test_ledger_digest_streams_large_file(self) -> None:
        (self.store / "events.jsonl").write_bytes(b"x" * 300000)
        expected = hashlib.sha256(b"x" * 300000).hexdigest()
        self.assertEqual(la.ledger_digest(self.store), expected)

    def test_checkpoint_deep_json_is_ledger_error(self) -> None:
        (self.store / "events.jsonl").write_bytes(b"{}\n")
        checkpoint = self.dir / "checkpoint.json"
        checkpoint.write_bytes(b"[" * 60000 + b"]" * 60000)
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, checkpoint, require=True)

    def test_agent_huge_timeouts_are_clean_errors(self) -> None:
        for extra in (["--timeout", str(10**18)], ["task", "--worker-timeout", str(10**18)]):
            if extra[0] == "task":
                args = [
                    sys.executable, str(AGENT), "--store", str(self.store),
                    "task", "--scope", "user:global", "--task", "t",
                    "--worker-timeout", str(10**18),
                ]
            else:
                args = [sys.executable, str(AGENT), "--store", str(self.store), *extra, "suggest", "--scope", "user:global", "--expected", "e", "--actual", "a"]
            result = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn("Traceback", result.stderr)


def _lesson_line(expected: str = "e", actual: str = "a") -> dict[str, object]:
    return {
        "v": 1, "kind": "lesson", "at": "2026-01-01T00:00:00Z",
        "id": lg.compute_id("user", "global", "other", expected, actual),
        "scope": {"kind": "user", "value": "global"},
        "trigger": "correction", "category": "other",
        "expected": expected, "actual": actual, "evidence": "",
        "keywords": [], "signature": lg.compute_signature("other", expected),
    }


class GoldenVectors(unittest.TestCase):
    def test_canonical_form_is_frozen(self) -> None:
        self.assertEqual(lg.canonical({"b": 1, "a": [1, 2]}), '{"a":[1,2],"b":1}')

    def test_compute_id_and_signature_are_frozen(self) -> None:
        self.assertEqual(
            lg.compute_id("user", "global", "other", "expected text", "actual text"),
            "2ca943d1cf26d6f7811fc53fa30755625a7d40d8337932de25edb91b915f4a7e",
        )
        self.assertEqual(
            lg.compute_signature("other", "expected text"),
            "aad0941f9bec5fc2b48113f0faae2d137cb4fea41d346895bb49ca22f6a55d6b",
        )

    def test_schema_covers_every_event_kind(self) -> None:
        schema = json.loads(
            (ROOT / "skill" / "references" / "schema.json").read_text(encoding="utf-8")
        )
        kinds = {entry["$ref"].rsplit("/", 1)[-1] for entry in schema["oneOf"]}
        self.assertEqual(kinds, {"lesson", "repeat", "blocked", "check", "proof"})


class ValidatorAndBranchCoverage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = self.dir / "store"
        self.store.mkdir(parents=True)

    def _write(self, *events: str) -> None:
        (self.store / "events.jsonl").write_text(
            "".join(line + "\n" for line in events), encoding="utf-8")

    def test_tampered_lesson_is_corrupt(self) -> None:
        event = _lesson_line()
        self._write(lg.canonical(event).replace('"e"', '"tampered"'))
        with self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)

    def test_duplicate_key_line_is_corrupt(self) -> None:
        self._write('{"v": 1, "v": 1}')
        with self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)

    def test_proof_without_check_is_corrupt(self) -> None:
        lesson = _lesson_line()
        proof = {
            "v": 1, "kind": "proof", "at": "2026-01-01T00:00:01Z",
            "id": lesson["id"], "positive_exit": 0, "negative_exit": 1, "ok": True,
        }
        self._write(lg.canonical(lesson), lg.canonical(proof))
        with self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)

    def test_check_inputs_rejects_other_interpreter_and_missing_files(self) -> None:
        checker = self.dir / "chk.py"
        checker.write_text("import sys\n", encoding="utf-8")
        good = self.dir / "good.txt"
        good.write_text("good\n", encoding="utf-8")
        bad = self.dir / "bad.txt"
        bad.write_text("bad\n", encoding="utf-8")
        wrong = {"positive": f"/bin/true {checker} {good}",
                 "negative": f"/bin/true {checker} {bad}", "cwd": str(self.dir)}
        with self.assertRaises(lg.LedgerError):
            lg.check_inputs(wrong)
        missing = {"positive": f"{sys.executable} {checker} {self.dir / 'nope.txt'}",
                   "negative": f"{sys.executable} {checker} {bad}", "cwd": str(self.dir)}
        with self.assertRaises(lg.LedgerError):
            lg.check_inputs(missing)

    def test_check_inputs_rejects_same_content_distinct_paths(self) -> None:
        checker = self.dir / "chk.py"
        checker.write_text("import sys\n", encoding="utf-8")
        one = self.dir / "one.txt"
        one.write_text("same\n", encoding="utf-8")
        two = self.dir / "two.txt"
        two.write_text("same\n", encoding="utf-8")
        check = {"positive": f"{sys.executable} {checker} {one}",
                 "negative": f"{sys.executable} {checker} {two}", "cwd": str(self.dir)}
        with self.assertRaises(lg.LedgerError):
            lg.check_inputs(check)

    def test_run_checker_timeout_returns_none(self) -> None:
        checker = self.dir / "sleep.py"
        checker.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        fixture = self.dir / "fix.txt"
        fixture.write_text("x\n", encoding="utf-8")
        code, message = lg.run_checker([checker, fixture], 1, 1, True)
        self.assertIsNone(code)
        self.assertIn("timed out", message)

    def test_check_prefix_detects_tampered_prefix(self) -> None:
        self._write(lg.canonical(_lesson_line()))
        checkpoint = self.dir / "checkpoint.json"
        state = la.check_prefix(self.store, checkpoint, require=False)
        checkpoint.write_text(lg.canonical(state), encoding="utf-8")
        ledger = self.store / "events.jsonl"
        # Evidence is outside id/signature coverage: the ledger stays
        # semantically valid, so only the checkpoint prefix digest can catch it.
        ledger.write_bytes(ledger.read_bytes().replace(b'"evidence":""', b'"evidence":"x"'))
        with self.assertRaises(lg.LedgerError) as cm:
            la.check_prefix(self.store, checkpoint, require=True)
        self.assertIn("ledger differs from trusted checkpoint", str(cm.exception))

    def test_dry_run_promote_and_recur_write_zero_bytes(self) -> None:
        added = run_cli("add", "--store", self.store, "--scope", "user:global",
                        "--trigger", "correction", "--category", "other",
                        "--expected", "dry run holds", "--actual", "it wrote")
        self.assertEqual(added.returncode, 0, added.stderr)
        lesson_id = json.loads(
            (self.store / "events.jsonl").read_text().splitlines()[0])["id"]
        checker = self.dir / "chk.py"
        checker.write_text("import sys\nsys.exit(0 if sys.argv[1].endswith('good.txt') else 1)\n",
                           encoding="utf-8")
        good = self.dir / "good.txt"
        good.write_text("good\n", encoding="utf-8")
        bad = self.dir / "bad.txt"
        bad.write_text("bad\n", encoding="utf-8")
        before = (self.store / "events.jsonl").read_bytes()
        promoted = run_cli(
            "promote", "--store", self.store, lesson_id,
            "--positive", f"{sys.executable} {checker} {good}",
            "--negative", f"{sys.executable} {checker} {bad}", "--dry-run")
        self.assertEqual(promoted.returncode, 0, promoted.stderr)
        recurred = run_cli("recur", "--store", self.store, lesson_id, "--dry-run")
        self.assertEqual(recurred.returncode, 0, recurred.stderr)
        self.assertEqual((self.store / "events.jsonl").read_bytes(), before)

    def test_export_include_open_and_stats_text(self) -> None:
        added = run_cli("add", "--store", self.store, "--scope", "user:global",
                        "--trigger", "correction", "--category", "other",
                        "--expected", "export me please", "--actual", "missing")
        self.assertEqual(added.returncode, 0, added.stderr)
        plain = run_cli("export", "--store", self.store)
        self.assertNotIn("export me please", plain.stdout)
        opened = run_cli("export", "--store", self.store, "--include-open")
        self.assertIn("export me please", opened.stdout)
        stats = run_cli("stats", "--store", self.store)
        self.assertEqual(stats.returncode, 0, stats.stderr)
        self.assertIn("lessons=1", stats.stdout)

    def test_run_missing_command_is_127_without_traceback(self) -> None:
        result = run_cli("run", "--store", self.store, "--scope", "user:global",
                         "--label", "missingcmd", "--", "/nonexistent/binary-xyz-123")
        self.assertEqual(result.returncode, 127)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
