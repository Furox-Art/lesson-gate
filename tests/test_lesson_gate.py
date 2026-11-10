import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skill" / "scripts" / "lesson_gate.py"
sys.path.insert(0, str(CLI.parent))
import lesson_gate as lg  # noqa: E402


def run_cli(*args, env=None, cwd=None):
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
    )


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"

    def cli(self, *args, **kwargs):
        return run_cli(args[0], "--store", str(self.store), *args[1:], **kwargs)

    def add(self, **overrides):
        data = {
            "scope": "user:global",
            "trigger": "correction",
            "category": "unverified_claim",
            "expected": "versions checked against PyPI before writing",
            "actual": "body used 1.14.2 while PyPI had 1.14.3",
            "evidence": "campaign draft",
            "keywords": "version,pypi",
        }
        data.update(overrides)
        result = self.cli(
            "add",
            "--scope",
            data["scope"],
            "--trigger",
            data["trigger"],
            "--category",
            data["category"],
            "--expected",
            data["expected"],
            "--actual",
            data["actual"],
            "--evidence",
            data["evidence"],
            "--keywords",
            data["keywords"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return re.search(r"id=([0-9a-f]{64})", result.stdout).group(1)

    def make_checker(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        checker = root / "checker.py"
        checker.write_text(
            "import pathlib, sys\n"
            "value = pathlib.Path(sys.argv[1]).read_text(encoding='utf-8').strip()\n"
            "sys.exit(0 if value == 'good' else 1)\n",
            encoding="utf-8",
        )
        good = root / "good.txt"
        good.write_text("good\n", encoding="utf-8")
        bad = root / "bad.txt"
        bad.write_text("bad\n", encoding="utf-8")

        def command(path: Path) -> str:
            return (
                f"{shlex.quote(Path(sys.executable).as_posix())} "
                f"{shlex.quote(checker.as_posix())} {shlex.quote(path.as_posix())}"
            )

        return command(good), command(bad), good

    def promote(self, lesson_id: str, root: Path | None = None):
        positive, negative, good = self.make_checker(root or Path(self.tmp.name) / "check")
        result = self.cli("promote", lesson_id, "--positive", positive, "--negative", negative)
        self.assertEqual(result.returncode, 0, result.stderr)
        return positive, negative, good

    def ledger(self) -> bytes:
        return (self.store / "events.jsonl").read_bytes()


class IdTests(unittest.TestCase):
    def test_whitespace_does_not_change_id(self):
        first = lg.compute_id("user", "global", "unverified_claim", "  check   versions ", "used 1.2")
        second = lg.compute_id("user", "global", "unverified_claim", "check versions", "used 1.2")
        self.assertEqual(first, second)

    def test_unicode_is_stable(self):
        first = lg.compute_id("user", "global", "other", "Sürüm  kontrolü", "yapılmadı")
        second = lg.compute_id("user", "global", "other", "Sürüm kontrolü", "yapılmadı")
        self.assertEqual(first, second)

    def test_scope_changes_id(self):
        first = lg.compute_id("user", "global", "other", "same", "same")
        second = lg.compute_id("repo", "a/b", "other", "same", "same")
        self.assertNotEqual(first, second)


class AddTests(Base):
    def test_add_is_deterministic_and_lf(self):
        lesson_id = self.add()
        data = self.ledger()
        self.assertNotIn(b"\r\n", data)
        self.assertTrue(data.endswith(b"\n"))
        event = json.loads(data.decode("utf-8").splitlines()[0])
        self.assertEqual(event["id"], lesson_id)
        self.assertEqual(data.decode("utf-8").splitlines()[0], lg.canonical(event))

    def test_duplicate_records_repeat(self):
        self.add()
        result = self.cli(
            "add",
            "--scope",
            "user:global",
            "--trigger",
            "correction",
            "--category",
            "unverified_claim",
            "--expected",
            "versions checked against PyPI before writing",
            "--actual",
            "body used 1.14.2 while PyPI had 1.14.3",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("repeat", result.stdout)
        payload = json.loads(self.cli("stats", "--json").stdout)
        self.assertEqual(payload["lessons"], 1)
        self.assertEqual(payload["repeat_events"], 1)

    def test_invalid_scope_exits_2(self):
        result = self.cli(
            "add",
            "--scope",
            "nope",
            "--trigger",
            "correction",
            "--category",
            "other",
            "--expected",
            "e",
            "--actual",
            "a",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("error:", result.stderr)

    def test_empty_expected_exits_2(self):
        result = self.cli(
            "add",
            "--scope",
            "user:global",
            "--trigger",
            "correction",
            "--category",
            "other",
            "--expected",
            "   ",
            "--actual",
            "a",
        )
        self.assertEqual(result.returncode, 2)

    def test_dry_run_writes_nothing(self):
        result = self.cli(
            "add",
            "--scope",
            "user:global",
            "--trigger",
            "self_audit",
            "--category",
            "other",
            "--expected",
            "e",
            "--actual",
            "a",
            "--dry-run",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry-run", result.stdout)
        self.assertFalse((self.store / "events.jsonl").exists())


class PreflightTests(Base):
    def test_empty_ledger_exits_0(self):
        result = self.cli("preflight")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("[OPEN]", result.stdout)

    def test_open_lesson_exits_1(self):
        self.add()
        result = self.cli("preflight")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[OPEN]", result.stdout)

    def test_allow_unverified_exits_0(self):
        self.add()
        self.assertEqual(self.cli("preflight", "--allow-unverified").returncode, 0)

    def test_keyword_filter(self):
        lesson_id = self.add()
        self.assertNotIn(lesson_id[:12], self.cli("preflight", "--text", "unrelated task").stdout)
        self.assertIn(lesson_id[:12], self.cli("preflight", "--text", "check pypi version").stdout)

    def test_scope_filter(self):
        user_id = self.add()
        project_id = self.add(scope="project:alpha", expected="project only rule")
        output = self.cli("preflight", "--scope", "project:beta").stdout
        self.assertIn(user_id[:12], output)
        self.assertNotIn(project_id[:12], output)
        self.assertIn(project_id[:12], self.cli("preflight", "--scope", "project:alpha").stdout)

    def test_limit_zero_lists_all(self):
        for index in range(3):
            self.add(expected=f"rule {index}")
        limited = self.cli("preflight", "--limit", "1")
        self.assertIn("2 more matched", limited.stdout)
        full = self.cli("preflight", "--limit", "0")
        self.assertEqual(full.stdout.count("[OPEN]"), 3)


class VerifyTests(Base):
    def test_promote_unknown_id_exits_2(self):
        result = self.cli("promote", "a" * 64, "--positive", "x", "--negative", "y")
        self.assertEqual(result.returncode, 2)

    def test_promote_requires_negative(self):
        lesson_id = self.add()
        result = self.cli("promote", lesson_id, "--positive", "x")
        self.assertEqual(result.returncode, 2)

    def test_verify_without_checks_exits_0(self):
        result = self.cli("verify")
        self.assertEqual(result.returncode, 0)
        self.assertIn("no checks", result.stdout)

    def test_verify_pass_records_and_export(self):
        lesson_id = self.add()
        self.promote(lesson_id)
        self.assertEqual(self.cli("preflight").returncode, 1)
        result = self.cli("verify", "--record")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)
        self.assertEqual(self.cli("preflight").returncode, 0)
        self.assertIn("[VERIFIED]", self.cli("preflight").stdout)
        exported = self.cli("export")
        self.assertIn("## lesson-gate rules", exported.stdout)
        self.assertIn("check+:", exported.stdout)
        self.assertNotIn(" at=", exported.stdout)

    def test_negative_that_passes_fails_verify(self):
        lesson_id = self.add()
        positive, _, _ = self.make_checker(Path(self.tmp.name) / "check")
        result = self.cli("promote", lesson_id, "--positive", positive, "--negative", positive)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL", result.stdout)

    def test_failed_verify_demotes(self):
        lesson_id = self.add()
        _, _, good = self.promote(lesson_id)
        self.assertEqual(self.cli("verify", "--record").returncode, 0)
        self.assertEqual(self.cli("preflight").returncode, 0)
        good.write_text("bad\n", encoding="utf-8")
        self.assertEqual(self.cli("verify", "--record").returncode, 1)
        self.assertEqual(self.cli("preflight").returncode, 1)

    def test_dry_run_verify_writes_nothing(self):
        lesson_id = self.add()
        self.promote(lesson_id)
        before = self.ledger()
        result = self.cli("verify", "--record", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no commands executed", result.stdout)
        self.assertEqual(self.ledger(), before)

    def test_paths_with_spaces(self):
        lesson_id = self.add()
        self.promote(lesson_id, Path(self.tmp.name) / "with space")
        result = self.cli("verify", "--record")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_corrupt_ledger_exits_2_and_does_not_write(self):
        self.store.mkdir(parents=True)
        (self.store / "events.jsonl").write_text("not json\n", encoding="utf-8")
        before = self.ledger()
        result = self.cli(
            "add",
            "--scope",
            "user:global",
            "--trigger",
            "correction",
            "--category",
            "other",
            "--expected",
            "e",
            "--actual",
            "a",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("corrupt ledger", result.stderr)
        self.assertEqual(self.ledger(), before)


class StatsTests(Base):
    def test_stats_json_shape(self):
        self.add()
        self.add(expected="second rule", actual="second actual")
        payload = json.loads(self.cli("stats", "--json").stdout)
        self.assertEqual(payload["lessons"], 2)
        self.assertEqual(payload["by_status"]["open"], 2)
        self.assertEqual(len(payload["open_ids"]), 2)


class DeterminismTests(Base):
    def test_export_is_byte_identical_across_hashseed(self):
        lesson_id = self.add()
        self.promote(lesson_id)
        self.assertEqual(self.cli("verify", "--record").returncode, 0)
        outputs = []
        for seed in ("0", "12345"):
            env = os.environ.copy()
            env["PYTHONHASHSEED"] = seed
            result = run_cli("export", "--store", str(self.store), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(result.stdout.encode("utf-8"))
        self.assertEqual(outputs[0], outputs[1])
        self.assertNotIn(b" at=", outputs[0])


if __name__ == "__main__":
    unittest.main()
