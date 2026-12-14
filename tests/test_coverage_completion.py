"""Coverage-completion tests for the CLI's defensive and platform branches.

Every test here targets a line that the happy-path suites never execute:
input validators, corrupt-ledger refusal paths, the threaded bounded-run
fallback, sandbox runtime-path guards, delivery-time output verification,
guard oversize handling, and the agent CLI's error exits. The win32-only
ledger-lock block is excluded via [tool.coverage.report] in pyproject.toml
because it cannot execute on the Linux CI runners this repo gates on.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import selectors
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skill" / "scripts"))
import lesson_agent as la
import lesson_gate as lg
from test_lesson_gate import SANDBOX_AVAILABLE


def _seed_lesson(
    store: Path,
    expected: str = "good output",
    actual: str = "bad output",
    scope: tuple[str, str] = ("user", "global"),
) -> str:
    with contextlib.redirect_stdout(io.StringIO()):
        lg.cmd_add(
            argparse.Namespace(
                scope=f"{scope[0]}:{scope[1]}",
                trigger="correction",
                category="other",
                expected=expected,
                actual=actual,
                evidence="",
                keywords="",
                store=str(store),
                dry_run=False,
            )
        )
    return lg.compute_id(scope[0], scope[1], "other", expected, actual)


def _write_checker(root: Path, *, fail_positive: bool = False) -> tuple[Path, Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    checker = root / "checker.py"
    positive = (
        "sys.exit(1)"
        if fail_positive
        else "sys.exit(0 if value == 'good' else 1 if value == 'bad' else 2)"
    )
    checker.write_text(
        "import pathlib, sys\n"
        "value = pathlib.Path(sys.argv[1]).read_text(encoding='utf-8').strip()\n"
        + positive
        + "\n",
        encoding="utf-8",
    )
    good = root / "good.txt"
    good.write_text("good\n", encoding="utf-8")
    bad = root / "bad.txt"
    bad.write_text("bad\n", encoding="utf-8")
    return checker, good, bad


def _command(*parts: Path) -> str:
    exe = Path(sys.executable).as_posix()
    return shlex.join([exe, *(p.as_posix() for p in parts)])


def _promote_output_check(
    store: Path, lid: str, root: Path, *, fail_positive: bool = False
) -> tuple[Path, Path, Path]:
    checker, good, bad = _write_checker(root, fail_positive=fail_positive)
    with contextlib.redirect_stdout(io.StringIO()):
        lg.cmd_promote(
            argparse.Namespace(
                id=lid,
                positive=_command(checker, good),
                negative=_command(checker, bad),
                cwd=str(root),
                target="output",
                store=str(store),
                dry_run=False,
            )
        )
    return checker, good, bad


def _verify(store: Path) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        lg.cmd_verify(
            argparse.Namespace(
                store=str(store),
                scope=None,
                dry_run=False,
                timeout=30,
                trusted_execution=True,
            )
        )


def _verify_output(store: Path, artifact: str) -> tuple[int, str]:
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = lg.verify_output(
            argparse.Namespace(
                store=str(store),
                scope=None,
                artifact=artifact,
                timeout=30,
                trusted_execution=True,
            )
        )
    return code, captured.getvalue()


class TimeoutValidationTests(unittest.TestCase):
    def test_valid_timeout_rejects_non_numbers_and_bools(self) -> None:
        self.assertFalse(lg._valid_timeout(True))
        self.assertFalse(lg._valid_timeout("30"))
        self.assertFalse(lg._valid_timeout(None))

    def test_valid_timeout_accepts_finite_floats_in_range(self) -> None:
        self.assertTrue(lg._valid_timeout(1.5))
        self.assertFalse(lg._valid_timeout(float("nan")))
        self.assertFalse(lg._valid_timeout(float("inf")))
        self.assertFalse(lg._valid_timeout(0.0))

    def test_timeout_arg_rejects_non_numeric_and_out_of_range(self) -> None:
        with self.assertRaises(argparse.ArgumentTypeError):
            lg._timeout_arg("abc")
        with self.assertRaises(argparse.ArgumentTypeError):
            lg._timeout_arg("0")
        with self.assertRaises(argparse.ArgumentTypeError):
            lg._timeout_arg("99999")
        self.assertEqual(lg._timeout_arg("30"), 30)


class ResolveStoreTests(unittest.TestCase):
    def test_default_store_falls_back_to_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                k: v for k, v in os.environ.items() if k != "LESSON_GATE_HOME"
            }
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            with mock.patch.dict(os.environ, env, clear=True):
                resolved = lg.resolve_store(None)
            self.assertEqual(resolved, Path(tmp) / ".qoder" / "lesson-gate")


class LedgerValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"

    def _lesson_event(self, **overrides: Any) -> dict[str, Any]:
        scope_kind, scope_value = "user", "global"
        expected, actual = "expected text", "actual text"
        event: dict[str, Any] = {
            "v": lg.SCHEMA_VERSION,
            "kind": "lesson",
            "at": "2026-01-02T03:04:05Z",
            "id": lg.compute_id(scope_kind, scope_value, "other", expected, actual),
            "signature": lg.compute_signature("other", expected),
            "scope": {"kind": scope_kind, "value": scope_value},
            "trigger": "correction",
            "category": "other",
            "expected": expected,
            "actual": actual,
            "evidence": "",
            "keywords": [],
        }
        event.update(overrides)
        return event

    def test_reject_nul_in_strings_dicts_and_lists(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg._reject_nul("a\x00b")
        with self.assertRaises(lg.LedgerError):
            lg._reject_nul({"k": ["v\x00"]})

    def test_validate_event_rejects_impossible_timestamp(self) -> None:
        event = self._lesson_event(at="2026-13-45T99:99:99Z")
        with self.assertRaises(lg.LedgerError):
            lg.validate_event(event, set(), set())

    def test_validate_legacy_check_without_hash_or_target(self) -> None:
        lid = _seed_lesson(self.store)
        legacy: dict[str, Any] = {
            "v": lg.SCHEMA_VERSION,
            "kind": "check",
            "at": "2026-01-02T03:04:05Z",
            "id": lid,
            "positive": "check good",
            "negative": "check bad",
            "cwd": None,
        }
        checks: set[str] = set()
        lg.validate_event(legacy, {lid}, checks)
        self.assertEqual(checks, {lid})

    def test_load_events_skips_blank_lines(self) -> None:
        _seed_lesson(self.store)
        path = lg.events_path(self.store)
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n" + lines[0] + "\n\n", encoding="utf-8")
        events = lg.load_events(self.store)
        self.assertEqual(len(events), 1)

    def test_load_events_surrogate_text_is_invalid_unicode(self) -> None:
        event = self._lesson_event()
        event["expected"] = "\ud800x"
        self.store.mkdir(parents=True, exist_ok=True)
        lg.events_path(self.store).write_text(
            json.dumps(event) + "\n", encoding="utf-8"
        )
        with self.assertRaises(lg.LedgerError):
            lg.load_events(self.store)

    def test_fold_ignores_non_string_proof_ids(self) -> None:
        self.assertEqual(lg.fold([{"kind": "proof", "id": 123}]), {})


class ScopeAndCommandParsingTests(unittest.TestCase):
    def test_parse_scope_rejects_unknown_kind_and_empty_value(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.parse_scope("bogus:value")
        with self.assertRaises(lg.LedgerError):
            lg.parse_scope("user:   ")

    def test_split_command_rejects_unbalanced_quotes_and_empty(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.split_command('"unterminated')
        with self.assertRaises(lg.LedgerError):
            lg.split_command("   ")

    def test_split_command_windows_branch_strips_quotes(self) -> None:
        with mock.patch.object(os, "name", "nt"):
            parts = lg.split_command(r'"C:\tools\python.exe" "a b"')
        self.assertEqual(parts, [r"C:\tools\python.exe", "a b"])


class CheckMaterialTests(unittest.TestCase):
    def test_equal_fixture_contents_rejected_after_read(self) -> None:
        paths = [Path("checker.py"), Path("good.txt"), Path("bad.txt")]
        with (
            mock.patch.object(lg, "check_inputs", return_value=paths),
            mock.patch.object(lg, "_read_bounded", return_value=b"same"),
            self.assertRaises(lg.LedgerError),
        ):
            lg.check_material({"positive": "p", "negative": "n"})


@unittest.skipUnless(SANDBOX_AVAILABLE, "Linux bubblewrap sandbox unavailable")
class RunCheckerSandboxPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.checker, self.fixture, _bad = _write_checker(self.root)

    def test_hostedtoolcache_runtime_prefix_is_accepted(self) -> None:
        prefix = self.root / "hosted" / "Python" / "3.12.0" / "x64"
        (prefix / "bin").mkdir(parents=True, exist_ok=True)
        fake_exe = prefix / "bin" / "python"
        fake_exe.touch()
        real_is_relative = Path.is_relative_to

        def fake_is_relative(self: Path, other: object) -> bool:
            if str(other) == "/opt/hostedtoolcache/Python":
                return str(self).startswith(str(prefix))
            return real_is_relative(self, Path(str(other)))

        with (
            mock.patch.object(sys, "base_prefix", str(prefix)),
            mock.patch.object(sys, "executable", str(fake_exe)),
            mock.patch.object(Path, "is_relative_to", fake_is_relative),
        ):
            code, _err = lg.run_checker([self.checker, self.fixture], 1, 10, False)
        self.assertNotEqual(code, 0)

    def test_unsupported_runtime_path_is_refused(self) -> None:
        with (
            mock.patch.object(sys, "base_prefix", "/tmp/fake-prefix"),
            mock.patch.object(sys, "executable", "/tmp/fake-prefix/bin/python"),
        ):
            code, err = lg.run_checker([self.checker, self.fixture], 1, 10, False)
        self.assertIsNone(code)
        self.assertIn("sandbox requires Python", err)


class RunCheckerFaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.checker, self.fixture, _bad = _write_checker(self.root)

    def test_popen_oserror_is_reported(self) -> None:
        with mock.patch.object(
            subprocess, "Popen", side_effect=OSError("boom")
        ):
            code, err = lg.run_checker([self.checker, self.fixture], 1, 10, True)
        self.assertIsNone(code)
        self.assertEqual(err, "boom")

    def test_stderr_flood_is_killed_by_watchdog(self) -> None:
        flood = self.root / "flood.py"
        flood.write_text(
            "import sys, time\n"
            "sys.stderr.write('x' * 2000000)\n"
            "sys.stderr.flush()\n"
            "time.sleep(10)\n",
            encoding="utf-8",
        )
        code, _err = lg.run_checker([flood, self.fixture], 1, 15, True)
        self.assertNotEqual(code, 0)

    def test_watchdog_tolerates_errlog_errors(self) -> None:
        import tempfile as tempfile_module

        class FakeLog:
            def __init__(self, real: Any) -> None:
                self._real = real
                self.calls = 0

            def tell(self) -> int:
                self.calls += 1
                if self.calls == 1:
                    raise ValueError("closed")
                return int(self._real.tell())

            def seek(self, *args: object) -> Any:
                return self._real.seek(*args)

            def read(self, n: int = -1) -> bytes:
                return bytes(self._real.read(n))

            def fileno(self) -> int:
                return int(self._real.fileno())

        class FakeTemp:
            def __init__(self, real: Any) -> None:
                self._real = real

            def __enter__(self) -> FakeLog:
                return FakeLog(self._real)

            def __exit__(self, *_exc: object) -> None:
                return None

        sleeper = self.root / "sleeper.py"
        sleeper.write_text(
            "import time\ntime.sleep(1.5)\n", encoding="utf-8"
        )
        with (
            tempfile_module.TemporaryFile(mode="w+b") as real_file,
            mock.patch.object(
                tempfile, "TemporaryFile", return_value=FakeTemp(real_file)
            ),
        ):
            code, _err = lg.run_checker([sleeper, self.fixture], 1, 10, True)
        self.assertEqual(code, 0)


class BoundedRunTests(unittest.TestCase):
    def _spawn(self, script: str) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "-c", script], stdout=subprocess.PIPE
        )

    def test_threaded_fallback_drains_normal_output(self) -> None:
        process = self._spawn("print('hello')")
        assert process.stdout is not None
        out = io.BytesIO()
        code, overflow = lg._run_bounded_threaded(
            process, process.stdout.fileno(), out, 10
        )
        self.assertEqual((code, overflow), (0, False))
        self.assertEqual(
            out.getvalue(), ("hello" + os.linesep).encode("utf-8")
        )

    def test_threaded_fallback_overflow_kills_and_reports_124(self) -> None:
        process = self._spawn("print('x' * 1000)")
        assert process.stdout is not None
        out = io.BytesIO()
        with mock.patch.object(lg, "_MAX_ARTIFACT_BYTES", 100):
            code, overflow = lg._run_bounded_threaded(
                process, process.stdout.fileno(), out, 10
            )
        self.assertEqual((code, overflow), (124, True))

    def test_threaded_fallback_timeout_raises(self) -> None:
        process = self._spawn("import time; time.sleep(5)")
        assert process.stdout is not None
        with self.assertRaises(subprocess.TimeoutExpired):
            lg._run_bounded_threaded(
                process, process.stdout.fileno(), io.BytesIO(), 0.2
            )

    def test_threaded_fallback_grandchild_holding_pipe_does_not_strand(self) -> None:
        script = (
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(2)'])\n"
            "print('leader')\n"
        )
        process = self._spawn(script)
        assert process.stdout is not None
        started = time.monotonic()
        code, overflow = lg._run_bounded_threaded(
            process, process.stdout.fileno(), io.BytesIO(), 10
        )
        elapsed = time.monotonic() - started
        self.assertEqual((code, overflow), (0, False))
        self.assertLess(elapsed, 4.0)

    def test_selector_failure_falls_back_to_threaded(self) -> None:
        class FakeSelector:
            def register(self, *_a: object) -> None:
                raise OSError("cannot poll")

            def select(self, *_a: object) -> list[object]:
                return []

            def close(self) -> None:
                return None

        out = io.BytesIO()
        with mock.patch.object(selectors, "DefaultSelector", FakeSelector):
            code, overflow = lg._run_bounded(
                [sys.executable, "-c", "print('hi')"], out, 10
            )
        self.assertEqual((code, overflow), (0, False))
        self.assertEqual(
            out.getvalue(), ("hi" + os.linesep).encode("utf-8")
        )

    def test_selector_deadline_raises_timeout(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            lg._run_bounded(
                [sys.executable, "-c", "import time; time.sleep(5)"],
                io.BytesIO(),
                0.3,
            )

    def test_selector_overflow_returns_124(self) -> None:
        with mock.patch.object(lg, "_MAX_ARTIFACT_BYTES", 100):
            code, overflow = lg._run_bounded(
                [sys.executable, "-c", "print('x' * 1000)"],
                io.BytesIO(),
                10,
            )
        self.assertEqual((code, overflow), (124, True))


class CmdRunEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"

    def _args(self, **overrides: Any) -> argparse.Namespace:
        data: dict[str, Any] = {
            "scope": "user:global",
            "label": "task",
            "trigger": "command_failure",
            "store": str(self.store),
            "timeout": 10,
            "argv": ["--", sys.executable, "-c", "pass"],
        }
        data.update(overrides)
        return argparse.Namespace(**data)

    def test_empty_label_rejected(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.cmd_run(self._args(label="  "))

    def test_missing_command_rejected(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.cmd_run(self._args(argv=[]))

    def test_invalid_timeout_rejected(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.cmd_run(self._args(timeout=0))

    def test_overflow_prints_and_returns_124(self) -> None:
        args = self._args(
            argv=["--", sys.executable, "-c", "print('x' * 1000)"],
            output=io.BytesIO(),
        )
        err = io.StringIO()
        with (
            mock.patch.object(lg, "_MAX_ARTIFACT_BYTES", 100),
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = lg.cmd_run(args)
        self.assertEqual(code, 124)
        self.assertIn("output exceeds", err.getvalue())

    def test_label_emptied_at_record_time_rejected(self) -> None:
        real_normalize = lg.normalize_text
        calls = {"n": 0}

        def flaky(text: str) -> str:
            calls["n"] += 1
            if calls["n"] == 2:
                return ""
            return real_normalize(text)

        args = self._args(argv=["--", sys.executable, "-c", "import sys; sys.exit(3)"])
        with (
            mock.patch.object(lg, "normalize_text", side_effect=flaky),
            self.assertRaises(lg.LedgerError),
        ):
            lg.cmd_run(args)


class CliEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"
        self.root = Path(self.tmp.name)

    def test_add_empty_actual_rejected(self) -> None:
        with (
            self.assertRaises(lg.LedgerError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            lg.cmd_add(
                argparse.Namespace(
                    scope="user:global",
                    trigger="correction",
                    category="other",
                    expected="good",
                    actual=" ",
                    evidence="",
                    keywords="",
                    store=str(self.store),
                    dry_run=False,
                )
            )

    def test_promote_rejects_non_directory_cwd(self) -> None:
        lid = _seed_lesson(self.store)
        with (
            self.assertRaises(lg.LedgerError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            lg.cmd_promote(
                argparse.Namespace(
                    id=lid,
                    positive="p",
                    negative="n",
                    cwd=str(self.root / "missing-dir"),
                    target="output",
                    store=str(self.store),
                    dry_run=False,
                )
            )

    def test_recur_unknown_id_rejected(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.cmd_recur(
                argparse.Namespace(
                    id="0" * 64, store=str(self.store), dry_run=False
                )
            )

    def test_main_negative_limit_is_error(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            code = lg.main(
                ["preflight", "--store", str(self.store), "--limit", "-1"]
            )
        self.assertEqual(code, lg.EXIT_ERROR)

    def test_main_store_that_is_a_file_is_oserror(self) -> None:
        file_store = self.root / "not-a-dir"
        file_store.write_text("x", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            code = lg.main(
                [
                    "add",
                    "--store",
                    str(file_store),
                    "--scope",
                    "user:global",
                    "--trigger",
                    "correction",
                    "--category",
                    "other",
                    "--expected",
                    "good",
                    "--actual",
                    "bad",
                ]
            )
        self.assertEqual(code, lg.EXIT_ERROR)

    def test_configure_console_tolerates_plain_streams(self) -> None:
        with (
            mock.patch.object(sys, "stdout", object()),
            mock.patch.object(sys, "stderr", object()),
        ):
            lg._configure_console()


class VerifyOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "check"
        self.store = Path(self.tmp.name) / "store"
        self.lid = _seed_lesson(self.store)
        self.checker, self.good, self.bad = _promote_output_check(
            self.store, self.lid, self.root
        )
        _verify(self.store)

    def test_missing_artifact_file_fails(self) -> None:
        code, out = _verify_output(self.store, str(self.root / "missing.bin"))
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertIn("staged output is missing", out)

    @unittest.skipIf(sys.platform == "win32", "POSIX permission bits required")
    def test_unreadable_artifact_fails(self) -> None:
        artifact = self.root / "locked.bin"
        artifact.write_bytes(b"data")
        artifact.chmod(0o000)
        try:
            code, out = _verify_output(self.store, str(artifact))
        finally:
            artifact.chmod(0o644)
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertIn("staged output is missing", out)

    def test_oversized_artifact_fails(self) -> None:
        artifact = self.root / "big.bin"
        with artifact.open("wb") as handle:
            handle.seek(lg._MAX_ARTIFACT_BYTES)
            handle.write(b"x")
        code, out = _verify_output(self.store, str(artifact))
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertIn("exceeds 16 MiB", out)

    def test_unverified_lesson_blocks_delivery(self) -> None:
        store2 = Path(self.tmp.name) / "store2"
        lid2 = _seed_lesson(store2)
        _checker, good2, _bad2 = _promote_output_check(
            store2, lid2, Path(self.tmp.name) / "check2", fail_positive=True
        )
        _verify(store2)
        code, _out = _verify_output(store2, str(good2))
        self.assertEqual(code, lg.EXIT_FAIL)

    def test_checker_changed_after_verification_fails(self) -> None:
        real_material = lg.check_material
        calls = {"n": 0}

        def flaky_material(check: Any) -> Any:
            calls["n"] += 1
            fingerprint, contents = real_material(check)
            if calls["n"] == 1:
                return fingerprint, contents
            return "0" * 64, contents

        with mock.patch.object(lg, "check_material", side_effect=flaky_material):
            code, out = _verify_output(self.store, str(self.good))
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertIn("checker changed", out)

    def test_checker_changed_during_delivery_fails(self) -> None:
        real_run_checker = lg.run_checker
        good = self.good

        def mutating_run_checker(
            paths: list[Path], fixture_index: int, timeout: float, trusted: bool
        ) -> tuple[int | None, str]:
            good.write_text("tampered\n", encoding="utf-8")
            return real_run_checker(paths, fixture_index, timeout, trusted)

        with mock.patch.object(lg, "run_checker", side_effect=mutating_run_checker):
            code, out = _verify_output(self.store, str(self.good))
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertIn("checker changed", out)


class GuardEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"

    def test_guard_requires_label_and_command(self) -> None:
        with self.assertRaises(lg.LedgerError):
            lg.cmd_guard(
                argparse.Namespace(
                    store=str(self.store),
                    scope="user:global",
                    also_scope=None,
                    label=" ",
                    trigger="command_failure",
                    timeout=10,
                    trusted_execution=True,
                    argv=["--", "true"],
                )
            )

    def test_guard_oversized_snapshot_withheld(self) -> None:
        def fake_run_bounded(
            _command: list[str], output: Any, _timeout: float
        ) -> tuple[int, bool]:
            output.write(b"x" * 500)
            return 0, False

        args = argparse.Namespace(
            store=str(self.store),
            scope="user:global",
            also_scope=None,
            label="task",
            trigger="command_failure",
            timeout=10,
            trusted_execution=True,
            argv=["--", sys.executable, "-c", "pass"],
        )
        out = io.StringIO()
        with (
            mock.patch.object(lg, "_run_bounded", side_effect=fake_run_bounded),
            mock.patch.object(lg, "_MAX_ARTIFACT_BYTES", 100),
            contextlib.redirect_stdout(out),
        ):
            code = lg.cmd_guard(args)
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertIn("guard: task stdout withheld", out.getvalue())


class AgentRuleFileTests(unittest.TestCase):
    def test_rule_files_rejects_bad_kind_and_oversized_value(self) -> None:
        with self.assertRaises(lg.LedgerError):
            la.rule_files("bogus-kind", "x")
        with self.assertRaises(lg.LedgerError):
            la.rule_files("forbid", "x" * 4097)

    def test_atomic_write_cleans_temp_on_fsync_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"
            with (
                mock.patch.object(
                    os, "fsync", side_effect=OSError("disk gone")
                ),
                self.assertRaises(OSError),
            ):
                la.atomic_write(target, b"data")
            if sys.platform != "win32":
                # Windows cannot unlink the still-open temp file; the
                # cleanup attempt itself is what this exercises there.
                self.assertEqual(list(Path(tmp).iterdir()), [])


class AgentLearnReviseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"

    def _learn_args(self, **overrides: Any) -> argparse.Namespace:
        data: dict[str, Any] = {
            "scope": "user:global",
            "category": "other",
            "trigger": "correction",
            "expected": "good",
            "actual": "bad",
            "keywords": "",
            "rule": None,
            "value": None,
            "store": self.store,
            "timeout": 30,
        }
        data.update(overrides)
        return argparse.Namespace(**data)

    def test_learn_requires_rule_and_value_together(self) -> None:
        with self.assertRaises(lg.LedgerError):
            la.learn(self._learn_args(rule="forbid", value=None))

    def test_learn_requires_nonempty_expected_and_actual(self) -> None:
        with (
            self.assertRaises(lg.LedgerError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            la.learn(self._learn_args(expected="  "))

    def test_revise_unknown_id_rejected(self) -> None:
        with (
            self.assertRaises(lg.LedgerError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            la.revise(
                argparse.Namespace(
                    id="0" * 64,
                    rule="forbid",
                    value="BAD",
                    store=self.store,
                    timeout=30,
                )
            )


class AgentSuggestTests(unittest.TestCase):
    def test_category_filter_excludes_other_lessons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            _seed_lesson(
                store, expected="alpha expected", actual="beta actual"
            )
            result = la.suggest(
                argparse.Namespace(
                    store=store,
                    scope=None,
                    category="broken_output",
                    expected="alpha expected",
                    actual="beta actual",
                )
            )
            self.assertEqual(result, [])


class AgentAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store"

    def test_audit_rejects_oversized_artifact(self) -> None:
        big = self.root / "big.bin"
        with big.open("wb") as handle:
            handle.seek(16 * 1024 * 1024)
            handle.write(b"x")
        with self.assertRaises(lg.LedgerError):
            la.audit(
                argparse.Namespace(
                    store=self.store,
                    scope=None,
                    artifact=big,
                    anchor=None,
                    timeout=30,
                )
            )

    def test_audit_with_anchor_runs_delivery_gate(self) -> None:
        _seed_lesson(self.store)
        checkpoint = self.root / "checkpoint.json"
        la.checkpoint(
            argparse.Namespace(
                store=self.store, action="save", checkpoint=checkpoint
            )
        )
        artifact = self.root / "candidate.txt"
        artifact.write_text("candidate\n", encoding="utf-8")
        code, result = la.audit(
            argparse.Namespace(
                store=self.store,
                scope=None,
                artifact=artifact,
                anchor=checkpoint,
                timeout=30,
            )
        )
        self.assertEqual(code, lg.EXIT_FAIL)
        self.assertFalse(result["allowed"])


class AgentReadCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_oversized_response_rejected(self) -> None:
        path = self.root / "response"
        path.write_bytes(b"x" * (la.MAX_BYTES + 1))
        with self.assertRaises(lg.LedgerError):
            la.read_candidate(path)

    def test_wrong_shape_rejected(self) -> None:
        path = self.root / "response"
        path.write_text(json.dumps({"candidate": 123}), encoding="utf-8")
        with self.assertRaises(lg.LedgerError):
            la.read_candidate(path)
        path.write_text(
            json.dumps({"candidate": "ok", "extra": 1}), encoding="utf-8"
        )
        with self.assertRaises(lg.LedgerError):
            la.read_candidate(path)


class AgentTaskFailureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store"

    def _task_args(self, **overrides: Any) -> argparse.Namespace:
        data: dict[str, Any] = {
            "scope": ["user:global"],
            "task": "prepare answer",
            "attempts": 1,
            "worker_timeout": 10,
            "anchor": None,
            "worker": ["--", sys.executable, "-c", "pass"],
            "store": self.store,
            "timeout": 30,
        }
        data.update(overrides)
        return argparse.Namespace(**data)

    def test_record_worker_failure_detects_ledger_change(self) -> None:
        _seed_lesson(self.store)
        with self.assertRaises(lg.LedgerError):
            la.record_worker_failure(
                self._task_args(), "boom", "0" * 64
            )

    def test_task_requires_worker_command(self) -> None:
        with self.assertRaises(lg.LedgerError):
            la.task(self._task_args(worker=[]))

    def test_task_rejects_oversized_task_text(self) -> None:
        with self.assertRaises(lg.LedgerError):
            la.task(self._task_args(task="x" * (la.MAX_BYTES + 1)))

    def test_task_rejects_oversized_request(self) -> None:
        with (
            mock.patch.object(la, "MAX_BYTES", 100),
            self.assertRaises(lg.LedgerError),
        ):
            la.task(self._task_args(task="x" * 90))

    def test_task_missing_worker_binary_records_failure(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = la.task(
                self._task_args(worker=["--", "/nonexistent/worker-xyz"])
            )
        self.assertEqual(code, 1)
        self.assertIn("worker failed or timed out", err.getvalue())

    def test_task_with_anchor_and_valid_worker_succeeds(self) -> None:
        checkpoint = self.root / "checkpoint.json"
        la.checkpoint(
            argparse.Namespace(
                store=self.store, action="save", checkpoint=checkpoint
            )
        )
        worker = self.root / "worker.py"
        worker.write_text(
            "import json, sys\n"
            "sys.stdin.read()\n"
            "sys.stdout.write(json.dumps({'candidate': 'ok'}))\n",
            encoding="utf-8",
        )
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = la.task(
                self._task_args(
                    worker=["--", sys.executable, str(worker)],
                    anchor=checkpoint,
                )
            )
        self.assertEqual(code, 0)
        self.assertEqual(captured.getvalue(), "ok")

    def test_task_delivery_crash_without_feedback_returns_1(self) -> None:
        lid = _seed_lesson(self.store)
        root = self.root / "check"
        _promote_output_check(self.store, lid, root)
        _verify(self.store)
        worker = self.root / "worker.py"
        worker.write_text(
            "import json, sys\n"
            "sys.stdin.read()\n"
            "sys.stdout.write(json.dumps({'candidate': 'weird'}))\n",
            encoding="utf-8",
        )
        err = io.StringIO()
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            code = la.task(
                self._task_args(
                    worker=["--", sys.executable, str(worker)],
                    attempts=2,
                )
            )
        self.assertEqual(code, 1)


class AgentCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store"

    def test_checkpoint_inside_store_rejected(self) -> None:
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, self.store / "cp.json", False)

    def test_oversized_checkpoint_rejected(self) -> None:
        path = self.root / "cp.json"
        path.write_bytes(b"x" * (1048576 + 1))
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, path, False)

    def test_invalid_checkpoint_json_rejected(self) -> None:
        path = self.root / "cp.json"
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, path, False)

    def test_checkpoint_wrong_keys_rejected(self) -> None:
        path = self.root / "cp.json"
        path.write_text(json.dumps({"bytes": 1}), encoding="utf-8")
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, path, False)

    def test_checkpoint_bad_bytes_type_rejected(self) -> None:
        path = self.root / "cp.json"
        path.write_text(
            json.dumps({"bytes": "x", "sha256": "0" * 64}), encoding="utf-8"
        )
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, path, False)

    def test_required_missing_checkpoint_rejected(self) -> None:
        with self.assertRaises(lg.LedgerError):
            la.check_prefix(self.store, self.root / "absent.json", True)


class ThreadedFallbackBranchTests(unittest.TestCase):
    def _spawn_pipe(
        self, script: str
    ) -> tuple[subprocess.Popen[bytes], int]:
        process = subprocess.Popen(
            [sys.executable, "-c", script], stdout=subprocess.PIPE
        )
        assert process.stdout is not None
        return process, process.stdout.fileno()

    def test_reader_exits_when_stop_set_after_first_chunk(self) -> None:
        real_event = threading.Event

        class FakeEvent:
            def __init__(self) -> None:
                self._real = real_event()
                self.calls = 0

            def is_set(self) -> bool:
                if self._real.is_set():
                    return True
                self.calls += 1
                return self.calls > 2

            def set(self) -> None:
                self._real.set()

            def wait(self, timeout: float | None = None) -> bool:
                return self._real.wait(timeout)

        process, fd = self._spawn_pipe("print('hello')")
        out = io.BytesIO()
        with mock.patch.object(threading, "Event", FakeEvent):
            code, overflow = lg._run_bounded_threaded(process, fd, out, 10)
        self.assertEqual((code, overflow), (0, False))
        self.assertEqual(
            out.getvalue(), ("hello" + os.linesep).encode("utf-8")
        )

    def test_reader_write_failure_ends_drain(self) -> None:
        class BadOutput:
            def write(self, _data: bytes) -> int:
                raise OSError("disk full")

        process, fd = self._spawn_pipe("print('hello')")
        code, overflow = lg._run_bounded_threaded(
            process, fd, BadOutput(), 10
        )
        self.assertEqual((code, overflow), (0, False))

    def test_threaded_overflow_reports_124(self) -> None:
        process, fd = self._spawn_pipe("print('x' * 100)")
        with mock.patch.object(lg, "_MAX_ARTIFACT_BYTES", 5):
            code, overflow = lg._run_bounded_threaded(
                process, fd, io.BytesIO(), 10
            )
        self.assertEqual((code, overflow), (124, True))

    def test_threaded_timeout_with_no_stdout_object(self) -> None:
        read_fd, write_fd = os.pipe()
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            stdout=write_fd,
        )
        os.close(write_fd)
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                lg._run_bounded_threaded(process, read_fd, io.BytesIO(), 0.2)
        finally:
            os.close(read_fd)
            process.wait()

    def test_threaded_grandchild_with_no_stdout_object(self) -> None:
        read_fd, write_fd = os.pipe()
        script = (
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(5)'])\n"
            "print('leader')\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", script], stdout=write_fd
        )
        os.close(write_fd)
        try:
            started = time.monotonic()
            code, overflow = lg._run_bounded_threaded(
                process, read_fd, io.BytesIO(), 10
            )
            elapsed = time.monotonic() - started
        finally:
            os.close(read_fd)
        self.assertEqual((code, overflow), (0, False))
        self.assertLess(elapsed, 4.0)

    def test_threaded_reader_tolerates_closed_fd(self) -> None:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"hello\n")
        os.close(write_fd)
        os.close(read_fd)
        process = subprocess.Popen(
            [sys.executable, "-c", "pass"], stdout=subprocess.DEVNULL
        )
        code, overflow = lg._run_bounded_threaded(
            process, read_fd, io.BytesIO(), 10
        )
        self.assertEqual((code, overflow), (0, False))

    def test_threaded_overflow_after_process_exit(self) -> None:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"x" * 1000)
        os.close(write_fd)
        process = subprocess.Popen(
            [sys.executable, "-c", "pass"], stdout=subprocess.DEVNULL
        )
        process.wait()
        try:
            with mock.patch.object(lg, "_MAX_ARTIFACT_BYTES", 5):
                code, overflow = lg._run_bounded_threaded(
                    process, read_fd, io.BytesIO(), 10
                )
        finally:
            os.close(read_fd)
        self.assertEqual((code, overflow), (124, True))

    def test_threaded_grandchild_stdout_close_failure_tolerated(self) -> None:
        class FakeStdout:
            def close(self) -> None:
                raise OSError("already closed")

        script = (
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(5)'])\n"
            "print('leader')\n"
        )
        process, fd = self._spawn_pipe(script)
        real_stdout = process.stdout
        process.stdout = FakeStdout()  # type: ignore[assignment]
        try:
            code, overflow = lg._run_bounded_threaded(
                process, fd, io.BytesIO(), 10
            )
        finally:
            process.stdout = real_stdout
            assert real_stdout is not None
            real_stdout.close()
        self.assertEqual((code, overflow), (0, False))


if __name__ == "__main__":
    unittest.main()
