import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skill" / "scripts" / "lesson_gate.py"
sys.path.insert(0, str(CLI.parent))
import lesson_gate as lg


def run_cli(*args: object, env: dict[str, str] | None = None,
            cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=cwd,
        timeout=120,
    )


def sandbox_available() -> bool:
    if sys.platform != "linux" or not shutil.which("bwrap"):
        return False
    return subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--", "/bin/true"],
                          check=False, capture_output=True, timeout=10).returncode == 0


SANDBOX_AVAILABLE = sandbox_available()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "store"

    def cli(self, *args: object, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] in {"verify", "gate"} and not SANDBOX_AVAILABLE:
            args = (*args, "--trusted-execution")
        return run_cli(args[0], "--store", str(self.store), *args[1:], **kwargs)

    def add(self, **overrides: str) -> str:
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
        match = re.search(r"id=([0-9a-f]{64})", result.stdout)
        assert match is not None
        return match.group(1)

    def make_checker(self, root: Path) -> tuple[str, str, Path]:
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

    def promote(self, lesson_id: str, root: Path | None = None) -> tuple[str, str, Path]:
        positive, negative, good = self.make_checker(root or Path(self.tmp.name) / "check")
        result = self.cli("promote", lesson_id, "--positive", positive, "--negative", negative)
        self.assertEqual(result.returncode, 0, result.stderr)
        return positive, negative, good

    def ledger(self) -> bytes:
        return (self.store / "events.jsonl").read_bytes()


class IdTests(unittest.TestCase):
    def test_whitespace_does_not_change_id(self) -> None:
        first = lg.compute_id("user", "global", "unverified_claim", "  check   versions ", "used 1.2")
        second = lg.compute_id("user", "global", "unverified_claim", "check versions", "used 1.2")
        self.assertEqual(first, second)

    def test_unicode_is_stable(self) -> None:
        first = lg.compute_id("user", "global", "other", "Sürüm  kontrolü", "yapılmadı")
        second = lg.compute_id("user", "global", "other", "Sürüm kontrolü", "yapılmadı")
        self.assertEqual(first, second)

    def test_scope_changes_id(self) -> None:
        first = lg.compute_id("user", "global", "other", "same", "same")
        second = lg.compute_id("repo", "a/b", "other", "same", "same")
        self.assertNotEqual(first, second)


class AddTests(Base):
    def test_add_is_deterministic_and_lf(self) -> None:
        lesson_id = self.add()
        data = self.ledger()
        self.assertNotIn(b"\r\n", data)
        self.assertTrue(data.endswith(b"\n"))
        event = json.loads(data.decode("utf-8").splitlines()[0])
        self.assertEqual(event["id"], lesson_id)
        self.assertEqual(data.decode("utf-8").splitlines()[0], lg.canonical(event))

    def test_duplicate_records_repeat(self) -> None:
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

    def test_invalid_scope_exits_2(self) -> None:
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

    def test_empty_expected_exits_2(self) -> None:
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

    def test_dry_run_writes_nothing(self) -> None:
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
    def test_empty_ledger_exits_0(self) -> None:
        result = self.cli("preflight")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("[OPEN]", result.stdout)

    def test_open_lesson_exits_1(self) -> None:
        self.add()
        result = self.cli("preflight")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[OPEN]", result.stdout)

    def test_allow_unverified_exits_0(self) -> None:
        self.add()
        self.assertEqual(self.cli("preflight", "--allow-unverified").returncode, 0)

    def test_keyword_filter(self) -> None:
        lesson_id = self.add()
        self.assertNotIn(lesson_id[:12], self.cli("preflight", "--text", "unrelated task").stdout)
        self.assertIn(lesson_id[:12], self.cli("preflight", "--text", "check pypi version").stdout)

    def test_scope_filter(self) -> None:
        user_id = self.add()
        project_id = self.add(scope="project:alpha", expected="project only rule")
        output = self.cli("preflight", "--scope", "project:beta").stdout
        self.assertIn(user_id[:12], output)
        self.assertNotIn(project_id[:12], output)
        self.assertIn(project_id[:12], self.cli("preflight", "--scope", "project:alpha").stdout)

    def test_limit_zero_lists_all(self) -> None:
        for index in range(3):
            self.add(expected=f"rule {index}")
        limited = self.cli("preflight", "--limit", "1")
        self.assertIn("2 more matched", limited.stdout)
        full = self.cli("preflight", "--limit", "0")
        self.assertEqual(full.stdout.count("[OPEN]"), 3)


class VerifyTests(Base):
    def test_promote_unknown_id_exits_2(self) -> None:
        result = self.cli("promote", "a" * 64, "--positive", "x", "--negative", "y")
        self.assertEqual(result.returncode, 2)

    def test_promote_requires_negative(self) -> None:
        lesson_id = self.add()
        result = self.cli("promote", lesson_id, "--positive", "x")
        self.assertEqual(result.returncode, 2)

    def test_verify_without_checks_exits_0(self) -> None:
        result = self.cli("verify")
        self.assertEqual(result.returncode, 0)
        self.assertIn("no checks", result.stdout)

    def test_verify_pass_records_and_export(self) -> None:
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

    def test_negative_that_passes_fails_verify(self) -> None:
        lesson_id = self.add()
        positive, negative, good = self.make_checker(Path(self.tmp.name) / "check")
        # A different bad fixture which the same checker incorrectly accepts.
        (good.parent / "checker.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        result = self.cli("promote", lesson_id, "--positive", positive, "--negative", negative)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL", result.stdout)

    def test_failed_verify_demotes(self) -> None:
        lesson_id = self.add()
        _, _, good = self.promote(lesson_id)
        self.assertEqual(self.cli("verify", "--record").returncode, 0)
        self.assertEqual(self.cli("preflight").returncode, 0)
        good.write_text("bad\n", encoding="utf-8")
        self.assertEqual(self.cli("verify", "--record").returncode, 1)
        self.assertEqual(self.cli("preflight").returncode, 1)

    def test_dry_run_verify_writes_nothing(self) -> None:
        lesson_id = self.add()
        self.promote(lesson_id)
        before = self.ledger()
        result = self.cli("verify", "--record", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no commands executed", result.stdout)
        self.assertEqual(self.ledger(), before)

    def test_paths_with_spaces(self) -> None:
        lesson_id = self.add()
        self.promote(lesson_id, Path(self.tmp.name) / "with space")
        result = self.cli("verify", "--record")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_corrupt_ledger_exits_2_and_does_not_write(self) -> None:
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


class LedgerTerminationTests(Base):
    def test_unterminated_record_is_rejected_without_writes_by_all_launchers(self) -> None:
        self.add()
        original = self.ledger()
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node is required to exercise the npm launcher")
        node_major = int(subprocess.run(
            [str(node), "--version"], check=False, capture_output=True, text=True, timeout=10,
        ).stdout.strip().lstrip("v").split(".", 1)[0])
        self.assertGreaterEqual(node_major, 18)
        env = dict(os.environ, LESSON_GATE_PYTHON=sys.executable,
                   PYTHONPATH=str(ROOT / "python" / "src"))
        launchers = (
            [sys.executable, str(CLI)],
            [sys.executable, "-m", "lesson_gate"],
            [node, str(ROOT / "npm" / "bin" / "lesson-gate.js")],
        )
        add = ["add", "--scope", "user:global", "--trigger", "correction",
               "--category", "unverified_claim", "--expected",
               "versions checked against PyPI before writing", "--actual"]
        operations = (
            ["stats", "--json"],
            [*add, "body used 1.14.2 while PyPI had 1.14.3"],
            [*add, "another failure"],
            [*add, "another failure", "--dry-run"],
        )
        for launcher in launchers:
            for ending in (b"", b"\r"):
                for operation in operations:
                    with self.subTest(launcher=launcher, ending=ending, operation=operation):
                        before = original[:-1] + ending
                        (self.store / "events.jsonl").write_bytes(before)
                        result = subprocess.run(
                            [*launcher, operation[0], "--store", str(self.store),
                             *operation[1:]],
                            check=False, capture_output=True, text=True, encoding="utf-8", env=env,
                        )
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertIn("corrupt ledger", result.stderr)
                        self.assertEqual(self.ledger(), before)

    def test_empty_and_terminated_ledgers_remain_appendable(self) -> None:
        self.add()
        original = self.ledger()
        for contents, expected_count in ((b"", 0), (original, 1),
                                         (original.replace(b"\n", b"\r\n"), 1)):
            with self.subTest(contents=contents):
                (self.store / "events.jsonl").write_bytes(contents)
                self.assertEqual(len(lg.load_events(self.store)), expected_count)
                self.add(actual="new failure")
                self.assertEqual(len(lg.load_events(self.store)), expected_count + 1)
                self.assertTrue(self.ledger().endswith(b"\n"))


class StatsTests(Base):
    def test_stats_json_shape(self) -> None:
        self.add()
        self.add(expected="second rule", actual="second actual")
        payload = json.loads(self.cli("stats", "--json").stdout)
        self.assertEqual(payload["lessons"], 2)
        self.assertEqual(payload["by_status"]["open"], 2)
        self.assertEqual(len(payload["open_ids"]), 2)


class DeterminismTests(Base):
    def test_export_is_byte_identical_across_hashseed(self) -> None:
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


class HardeningTests(Base):
    def test_unrelated_commands_rejected(self) -> None:
        lid = self.add()
        positive = f'{shlex.quote(sys.executable)} -c "raise SystemExit(0)"'
        negative = f'{shlex.quote(sys.executable)} -c "raise SystemExit(1)"'
        self.assertEqual(self.cli("promote", lid, "--positive", positive, "--negative", negative).returncode, 2)

    def test_identical_fixture_rejected(self) -> None:
        lid = self.add()
        positive, _, _ = self.make_checker(Path(self.tmp.name) / "check")
        self.assertEqual(self.cli("promote", lid, "--positive", positive, "--negative", positive).returncode, 2)

    def test_negative_crash_not_proof(self) -> None:
        lid = self.add()
        positive, negative, good = self.make_checker(Path(self.tmp.name) / "check")
        (good.parent / "checker.py").write_text(
            "import pathlib, sys\nif pathlib.Path(sys.argv[1]).read_text().strip() == 'bad':\n    raise RuntimeError('crash')\n",
            encoding="utf-8")
        self.assertEqual(self.cli("promote", lid, "--positive", positive, "--negative", negative).returncode, 0)
        self.assertEqual(self.cli("verify").returncode, 1)

    def test_invalid_proof_fails_closed(self) -> None:
        lid = self.add()
        self.promote(lid)
        with (self.store / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"v":1,"kind":"proof","id":lid,"at":lg.now_utc(),
                                "positive_exit":1,"negative_exit":0,"ok":True,"check_hash":"a"*64})+"\n")
        before = self.ledger()
        self.assertEqual(self.cli("preflight").returncode, 2)
        self.assertEqual(self.cli("verify").returncode, 2)
        self.assertEqual(self.ledger(), before)

    def test_unknown_event_fails_closed(self) -> None:
        lid = self.add()
        with (self.store / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"kind":"unknown","id":lid})+"\n")
        self.assertEqual(self.cli("stats").returncode, 2)

    def test_regression_without_record(self) -> None:
        lid = self.add()
        _, _, good = self.promote(lid)
        self.assertEqual(self.cli("verify").returncode, 0)
        good.write_text("bad changed\n", encoding="utf-8")
        self.assertEqual(self.cli("preflight").returncode, 1)
        self.assertEqual(self.cli("verify").returncode, 1)
        self.assertEqual(self.cli("preflight").returncode, 1)
        self.assertIn("No lessons exported", self.cli("export").stdout)

    def test_legacy_proof_requires_reverification(self) -> None:
        lid = self.add()
        self.promote(lid)
        with (self.store / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"v":1,"kind":"proof","id":lid,"at":lg.now_utc(),
                                "positive_exit":0,"negative_exit":1,"ok":True})+"\n")
        self.assertEqual(self.cli("preflight").returncode, 1)
        self.assertEqual(self.cli("verify").returncode, 0)

    def test_phrase_and_multiple_scopes(self) -> None:
        a = self.add(scope="project:alpha", expected="a", keywords="release notes")
        b = self.add(scope="repo:owner/name", expected="b", keywords="release notes")
        output = self.cli("preflight","--scope","project:alpha","--scope","repo:owner/name",
                          "--text","Write release notes").stdout
        self.assertIn(a[:12], output)
        self.assertIn(b[:12], output)
        self.assertNotIn(a[:12], self.cli("preflight","--text","release only").stdout)

    def test_concurrent_add(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        args = ("add","--scope","user:global","--trigger","correction","--category","other",
                "--expected","same","--actual","same")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.cli(*args), range(16)))
        self.assertTrue(all(r.returncode == 0 for r in results), [r.stderr for r in results])
        stats = json.loads(self.cli("stats","--json").stdout)
        self.assertEqual(stats["lessons"],1)
        self.assertEqual(stats["repeat_events"],15)

    def test_run_captures_nonzero_without_arguments(self) -> None:
        r = self.cli("run","--scope","project:alpha","--label","build","--",
                     sys.executable,"-c","raise SystemExit(7) # SECRET-ARGUMENT")
        self.assertEqual(r.returncode,7)
        self.assertNotIn(b"SECRET-ARGUMENT",self.ledger())
        self.assertEqual(json.loads(self.cli("stats","--json").stdout)["lessons"],1)
        self.assertEqual(self.cli("run","--scope","project:alpha","--label","build","--",
                                  sys.executable,"-c","raise SystemExit(0)").returncode,0)
        self.assertEqual(json.loads(self.cli("stats","--json").stdout)["lessons"],1)

    @unittest.skipUnless(SANDBOX_AVAILABLE, "Linux bubblewrap sandbox unavailable")
    def test_sandbox_hides_host_files_and_environment(self) -> None:
        lid = self.add()
        positive, negative, good = self.make_checker(Path(self.tmp.name) / "check")
        host_file = Path(self.tmp.name) / "host-only.txt"
        host_file.write_text("host fixture",encoding="utf-8")
        (good.parent / "checker.py").write_text(
            f"import os, pathlib, sys\nassert not pathlib.Path({str(host_file)!r}).exists()\n"
            "assert 'LESSON_TEST_SENTINEL' not in os.environ\n"
            "raise SystemExit(0 if pathlib.Path(sys.argv[1]).read_text().strip() == 'good' else 1)\n",
            encoding="utf-8")
        self.assertEqual(self.cli("promote",lid,"--positive",positive,"--negative",negative).returncode,0)
        env = dict(os.environ, LESSON_TEST_SENTINEL="present")
        r = self.cli("verify",env=env)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)

    def test_missing_sandbox_never_falls_back(self) -> None:
        from unittest.mock import patch
        # lg.shutil is the very module object imported here, so patching it
        # directly is the same patch the CLI resolves through its own globals.
        with patch.object(shutil, "which", return_value=None):
            code, reason = lg.run_checker([Path("checker.py"), Path("fixture")], 1, 1, False)
        self.assertIsNone(code)
        self.assertIn("sandbox unavailable", reason)

    def test_wrong_proof_hash_is_stale(self) -> None:
        lid = self.add()
        self.promote(lid)
        with (self.store / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"v":1,"kind":"proof","id":lid,"at":lg.now_utc(),
                                "positive_exit":0,"negative_exit":1,"ok":True,"check_hash":"a"*64})+"\n")
        self.assertEqual(self.cli("preflight").returncode, 1)
        self.assertIn("No lessons exported", self.cli("export").stdout)

    def test_negative_exit_two_not_proof(self) -> None:
        lid = self.add()
        pos, neg, good = self.make_checker(Path(self.tmp.name) / "check")
        (good.parent / "checker.py").write_text(
            "import pathlib, sys\nraise SystemExit(0 if pathlib.Path(sys.argv[1]).read_text().strip() == 'good' else 2)\n",
            encoding="utf-8")
        self.assertEqual(self.cli("promote", lid, "--positive", pos, "--negative", neg).returncode, 0)
        self.assertEqual(self.cli("verify").returncode, 1)

    def test_no_sandbox_fails_closed(self) -> None:
        lid = self.add()
        self.promote(lid)
        # An empty PATH makes shutil.which("bwrap") fail inside the CLI, so this
        # exercises the fail-closed branch on every platform, including Linux CI.
        nobin = Path(self.tmp.name) / "nobin"
        nobin.mkdir()
        env = dict(os.environ, PATH=str(nobin))
        self.assertEqual(run_cli("verify","--store",str(self.store),env=env).returncode,1)


class LearningLoopTests(Base):
    def guard(self, *command: object, scope: str = "project:alpha",
              extra: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
        args = ["guard", "--scope", scope, "--label", "task", *extra]
        if not SANDBOX_AVAILABLE:
            args.append("--trusted-execution")
        return self.cli(*args, "--", *command)

    def test_recurrence_reopens_and_requires_changed_control(self) -> None:
        lid = self.add()
        pos, neg, good = self.promote(lid)
        self.assertEqual(self.cli("verify").returncode, 0)
        self.assertEqual(self.cli("recur", lid).returncode, 0)
        self.assertEqual(self.cli("preflight").returncode, 1)
        self.assertEqual(self.cli("verify").returncode, 1)
        self.assertEqual(self.cli("promote",lid,"--positive",pos,"--negative",neg).returncode,2)
        stats=json.loads(self.cli("stats","--json").stdout)
        self.assertIn(lid,stats["review_required_ids"])
        checker=good.parent/"checker.py"
        checker.write_text(checker.read_text()+"\n# revised control\n",encoding="utf-8")
        self.assertEqual(self.cli("promote",lid,"--positive",pos,"--negative",neg).returncode,0)
        self.assertEqual(self.cli("verify").returncode,0)
        self.assertEqual(self.cli("preflight").returncode,0)

    def test_identical_add_invalidates_verified_lesson(self) -> None:
        lid=self.add()
        self.promote(lid)
        self.assertEqual(self.cli("verify").returncode,0)
        self.assertEqual(self.add(),lid)
        self.assertEqual(self.cli("gate","--phase","delivery").returncode,1)
        self.assertIn("No lessons exported",self.cli("export").stdout)

    def test_gate_checks_all_scope_debt_without_keyword_filter(self) -> None:
        lid=self.add(scope="project:alpha",keywords="unrelated word")
        self.assertEqual(self.cli("gate","--phase","start","--scope","project:beta").returncode,0)
        result=self.cli("gate","--phase","start","--scope","project:alpha")
        self.assertEqual(result.returncode,1)
        self.assertIn(lid[:12],result.stdout)

    def test_guard_blocks_before_host_execution(self) -> None:
        self.add(scope="project:alpha")
        marker=Path(self.tmp.name)/"executed"
        result=self.guard(sys.executable,"-c",f"from pathlib import Path; Path({str(marker)!r}).touch()")
        self.assertEqual(result.returncode,1)
        self.assertFalse(marker.exists())

    def test_guard_captures_failure_and_withholds_stdout(self) -> None:
        result=self.guard(sys.executable,"-c","print('UNAPPROVED_RESULT'); raise SystemExit(7)")
        self.assertEqual(result.returncode,7)
        self.assertNotIn("UNAPPROVED_RESULT",result.stdout)
        self.assertIn("delivery BLOCKED",result.stdout)
        self.assertEqual(json.loads(self.cli("stats","--json").stdout)["lessons"],1)

    def test_guard_blocks_delivery_after_new_correction(self) -> None:
        args=[sys.executable,str(CLI),"add","--store",str(self.store),"--scope","project:alpha",
              "--trigger","correction","--category","other","--expected","good","--actual","bad"]
        code=f"import subprocess; subprocess.run({args!r},check=True); print('UNAPPROVED_RESULT')"
        result=self.guard(sys.executable,"-c",code)
        self.assertEqual(result.returncode,1,result.stdout+result.stderr)
        self.assertNotIn("UNAPPROVED_RESULT",result.stdout)
        self.assertIn("delivery BLOCKED",result.stdout)

    def test_guard_releases_stdout_only_on_success(self) -> None:
        lid=self.add(scope="project:alpha")
        self.promote(lid)
        result=self.guard(sys.executable,"-c","print('APPROVED_RESULT')")
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn("start PASS",result.stdout)
        self.assertIn("delivery PASS",result.stdout)
        self.assertGreater(result.stdout.index("APPROVED_RESULT"),result.stdout.index("delivery PASS"))

    def test_guard_additional_scope_is_enforced(self) -> None:
        self.add(scope="repo:owner/name")
        result=self.guard(sys.executable,"-c","print('UNAPPROVED_RESULT')",
                          extra=("--also-scope","repo:owner/name"))
        self.assertEqual(result.returncode,1)
        self.assertNotIn("UNAPPROVED_RESULT",result.stdout)


    def output_control(self) -> str:
        lid = self.add(scope="project:alpha", expected="task output must be good")
        positive, negative, _ = self.make_checker(Path(self.tmp.name) / "output-check")
        result = self.cli("promote", lid, "--positive", positive, "--negative", negative, "--target", "output")
        self.assertEqual(result.returncode, 0, result.stderr)
        return lid

    def test_live_output_is_blocked_and_corrected_retry_passes(self) -> None:
        lid = self.output_control()
        result = self.guard(sys.executable, "-c", "print('bad')")
        self.assertEqual(result.returncode, 1, result.stdout+result.stderr)
        self.assertIn(f"output: FAIL id={lid}", result.stdout)
        self.assertIn("task stdout withheld", result.stdout)
        stats = json.loads(self.cli("stats", "--json").stdout)
        self.assertEqual(stats["blocked_attempts"], 1)
        self.assertEqual(stats["review_required_ids"], [])
        result = self.guard(sys.executable, "-c", "print('good')")
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertTrue(result.stdout.endswith("good\n"))

    def test_delivery_requires_actual_output_when_control_registered(self) -> None:
        self.output_control()
        self.assertEqual(self.cli("gate", "--phase", "start").returncode, 0)
        self.assertEqual(self.cli("gate", "--phase", "delivery").returncode, 1)
        output = Path(self.tmp.name)/"candidate"
        output.write_text("good", encoding="utf-8")
        self.assertEqual(self.cli("gate", "--phase", "delivery", "--artifact", str(output)).returncode, 0)

    def test_unrunnable_output_checker_never_releases_output(self) -> None:
        lid = self.add(scope="project:alpha")
        positive, negative, good = self.make_checker(Path(self.tmp.name)/"output-check")
        (good.parent/"checker.py").write_text(
            "import pathlib, sys\ns=pathlib.Path(sys.argv[1]).read_text().strip()\n"
            "if s not in ('good','bad'): raise RuntimeError('unexpected')\n"
            "raise SystemExit(0 if s=='good' else 1)\n", encoding="utf-8")
        self.assertEqual(self.cli("promote",lid,"--positive",positive,"--negative",negative,"--target","output").returncode,0)
        result = self.guard(sys.executable,"-c","print('UNAPPROVED_RESULT')")
        self.assertEqual(result.returncode,1,result.stdout+result.stderr)
        self.assertNotIn("UNAPPROVED_RESULT",result.stdout)
        self.assertEqual(json.loads(self.cli("stats","--json").stdout)["blocked_attempts"],0)


class CycleFixTests(Base):
    def test_verify_after_recur_writes_failed_proof(self) -> None:
        lid = self.add()
        self.promote(lid)
        self.assertEqual(self.cli("verify").returncode, 0)
        self.assertEqual(self.cli("recur", lid).returncode, 0)

        def proofs() -> list[dict[str, Any]]:
            return [e for e in lg.load_events(self.store)
                    if e.get("kind") == "proof" and e.get("id") == lid]

        before = proofs()
        self.assertGreaterEqual(len(before), 1)
        result = self.cli("verify")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("recurrence requires revised control", result.stdout)
        after = proofs()
        self.assertEqual(len(after), len(before) + 1)
        self.assertIs(after[-1]["ok"], False)
        self.assertIsNone(after[-1]["positive_exit"])
        stats = json.loads(self.cli("stats", "--json").stdout)
        self.assertIn(lid, stats["review_required_ids"])

    def test_verify_reason_stays_on_result_line(self) -> None:
        lid = self.add()
        positive, negative, good = self.make_checker(Path(self.tmp.name) / "check")
        (good.parent / "checker.py").write_text(
            "import pathlib, sys\n"
            "print('FAKEPASS id=x\\nsecond injected line', file=sys.stderr)\n"
            "v = pathlib.Path(sys.argv[1]).read_text().strip()\n"
            "sys.exit(0 if v == 'good' else 1)\n",
            encoding="utf-8")
        result = self.cli("promote", lid, "--positive", positive, "--negative", negative)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("verify")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertFalse(any(line.startswith("FAKEPASS") for line in lines))
        self.assertFalse(any(line.startswith("second injected") for line in lines))
        self.assertIn("FAKEPASS id=x second injected line", result.stdout)

    def test_keywords_are_deduplicated_case_insensitively(self) -> None:
        self.add(keywords="Version, version,,A,,a")
        lessons = [e for e in lg.load_events(self.store) if e.get("kind") == "lesson"]
        self.assertEqual(lessons[-1]["keywords"], ["version", "a"])

    def test_bom_ledger_loads_and_stays_appendable(self) -> None:
        self.add()
        original = self.ledger()
        (self.store / "events.jsonl").write_bytes(b"\xef\xbb\xbf" + original)
        self.assertEqual(len(lg.load_events(self.store)), 1)
        self.add(actual="new failure")
        self.assertEqual(len(lg.load_events(self.store)), 2)

    def test_invalid_utf8_ledger_exits_2_with_corrupt_message(self) -> None:
        self.store.mkdir(parents=True)
        (self.store / "events.jsonl").write_bytes(b"\xff\xfe\n")
        result = self.cli("stats")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("corrupt ledger", result.stderr)

    def test_package_main_module_import_does_not_exit(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(ROOT / "python" / "src"))
        result = subprocess.run(
            [sys.executable, "-c", "import lesson_gate.__main__; print('alive')"],
            check=False, capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("alive", result.stdout)

    def test_export_json_is_deterministic_and_timestamp_free(self) -> None:
        lid = self.add()
        self.promote(lid)
        self.assertEqual(self.cli("verify").returncode, 0)
        outputs: list[bytes] = []
        for seed in ("0", "12345"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            result = run_cli("export", "--format", "json", "--store", str(self.store), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(result.stdout.encode("utf-8"))
        self.assertEqual(outputs[0], outputs[1])
        payload = json.loads(outputs[0])
        self.assertEqual(payload["lessons"][0]["id"], lid)
        self.assertEqual(payload["lessons"][0]["status"], "verified")
        self.assertIn("checker.py", payload["lessons"][0]["check"]["positive"])
        self.assertNotIn("at", payload["lessons"][0])
        self.assertIn("## lesson-gate rules", self.cli("export").stdout)

    def test_cli_copies_and_versions_in_sync(self) -> None:
        import tomllib

        copies = [
            ROOT / "python" / "src" / "lesson_gate" / "cli.py",
            ROOT / "skill" / "scripts" / "lesson_gate.py",
            ROOT / "npm" / "bin" / "lesson_gate.py",
        ]
        blobs = [path.read_bytes() for path in copies]
        self.assertEqual(blobs[0], blobs[1])
        self.assertEqual(blobs[0], blobs[2])
        versions: set[str] = set()
        for path in copies:
            match = re.search(r'^VERSION = "([^"]+)"', path.read_text(encoding="utf-8"), re.MULTILINE)
            self.assertIsNotNone(match)
            versions.add(match.group(1))  # type: ignore[union-attr]
        init_match = re.search(
            r'^__version__ = "([^"]+)"',
            (ROOT / "python" / "src" / "lesson_gate" / "__init__.py").read_text(encoding="utf-8"),
            re.MULTILINE)
        self.assertIsNotNone(init_match)
        versions.add(init_match.group(1))  # type: ignore[union-attr]
        manifest = tomllib.loads((ROOT / "python" / "pyproject.toml").read_text(encoding="utf-8"))
        versions.add(manifest["project"]["version"])
        versions.add(json.loads((ROOT / "npm" / "package.json").read_text(encoding="utf-8"))["version"])
        self.assertEqual(len(versions), 1, versions)
        (version,) = versions
        self.assertIn(f"Version **{version}**", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn(f"`{version}`", (ROOT / "SECURITY.md").read_text(encoding="utf-8"))
        citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
        self.assertIn(f"version: {version}", citation)


if __name__ == "__main__":
    unittest.main()
