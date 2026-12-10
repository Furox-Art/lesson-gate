import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from test_lesson_gate import SANDBOX_AVAILABLE

AGENT = Path(__file__).resolve().parents[1] / "skill/scripts/lesson_agent.py"


class AgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = self.root / "ledger"

    def call(self, *args: object, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        kwargs.setdefault("timeout", 120)
        return subprocess.run([sys.executable, str(AGENT), "--store", str(self.store),
                               *map(str,args)], check=False, text=True, capture_output=True, **kwargs)

    def learn(self, expected: str = "No forbidden marker", actual: str = "Forbidden marker present",
              rule: str | None = "forbid", value: str = "BAD") -> subprocess.CompletedProcess[str]:
        args = ["learn","--scope","project:demo","--expected",expected,"--actual",actual]
        if rule:
            args.extend(["--rule",rule,"--value",value])
        return self.call(*args)

    def worker(self, source: str) -> Path:
        p = self.root / "worker.py"
        p.write_text(source,encoding="utf-8")
        return p

    def task(self, worker: Path, attempts: int = 3) -> subprocess.CompletedProcess[str]:
        return self.call("task","--scope","project:demo","--task","prepare answer",
                         "--attempts",str(attempts),"--",sys.executable,str(worker))

    def test_unstructured_lesson_is_persisted_but_not_claimed_learned(self) -> None:
        result = self.learn(rule=None)
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"],"open")
        recall = self.call("recall","--scope","project:demo")
        self.assertEqual(json.loads(recall.stdout)[0]["status"],"open")

    def test_open_lesson_blocks_worker(self) -> None:
        self.learn(rule=None)
        worker = self.worker("raise RuntimeError('must not run')")
        r = self.task(worker)
        self.assertEqual(r.returncode,1)
        self.assertIn("start BLOCKED",r.stderr)

    def test_recall_ranks_without_merging_and_excludes_other_scope(self) -> None:
        self.learn(expected="Check release version",actual="old version",rule=None)
        self.learn(expected="Check file layout",actual="bad layout",rule=None)
        r=self.call("recall","--scope","project:demo","--query","RELEASE version")
        rows=json.loads(r.stdout)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["rule"],"Check release version")
        self.assertGreater(rows[0]["match"],rows[1]["match"])
        self.assertEqual(json.loads(self.call("recall","--scope","project:elsewhere").stdout),[])

    def test_worker_failure_persists_without_raw_output(self) -> None:
        worker=self.worker("print('SECRET_PAYLOAD'); raise SystemExit(7)")
        r=self.task(worker)
        self.assertEqual(r.returncode,1)
        self.assertEqual(r.stdout,"")
        events=(self.store/"events.jsonl").read_text()
        self.assertIn("candidate worker exits 7",events)
        self.assertNotIn("SECRET_PAYLOAD",events)

    def test_invalid_worker_response_persists(self) -> None:
        r=self.task(self.worker("print('not json')"))
        self.assertEqual(r.returncode,1)
        self.assertEqual(r.stdout,"")
        self.assertIn("invalid worker response",(self.store/"events.jsonl").read_text())

    def test_checkpoint_detects_truncation_and_allows_append(self) -> None:
        self.learn(rule=None)
        anchor=self.root/"anchor.json"
        self.assertEqual(self.call("checkpoint","save","--checkpoint",anchor).returncode,0)
        self.learn(expected="second",actual="bad",rule=None)
        self.assertEqual(self.call("checkpoint","check","--checkpoint",anchor).returncode,0)
        self.assertEqual(self.call("checkpoint","save","--checkpoint",anchor).returncode,0)
        (self.store/"events.jsonl").write_text("",encoding="utf-8")
        self.assertEqual(self.call("checkpoint","check","--checkpoint",anchor).returncode,2)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_auto_control_and_repair_loop_across_processes(self) -> None:
        r=self.learn()
        self.assertEqual(r.returncode,0,r.stderr)
        lid=json.loads(r.stdout)["id"]
        worker=self.worker("import json,sys\nr=json.load(sys.stdin)\n"
            "assert r['rules'][0]['status']=='verified'\n"
            "if r['attempt']==1: candidate='BAD'\n"
            "else:\n assert r['feedback'][0]['id']==r['rules'][0]['id']\n candidate='corrected'\n"
            "print(json.dumps({'candidate':candidate}))\n")
        r=self.task(worker)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(r.stdout,"corrected")
        self.assertIn("candidate 1 rejected",r.stderr)
        rows=json.loads(self.call("recall","--scope","project:demo").stdout)
        self.assertEqual(rows[0]["id"],lid)
        self.assertEqual(rows[0]["blocked_attempts"],1)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_retry_budget_and_no_leak(self) -> None:
        self.assertEqual(self.learn().returncode,0)
        worker=self.worker("import json; print(json.dumps({'candidate':'BAD'}))")
        r=self.task(worker,attempts=2)
        self.assertEqual(r.returncode,1,r.stderr)
        self.assertEqual(r.stdout,"")
        self.assertEqual(json.loads(self.call("recall","--scope","project:demo").stdout)[0]["blocked_attempts"],2)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_escaped_repeat_does_not_silently_recertify(self) -> None:
        self.assertEqual(self.learn().returncode,0)
        r=self.learn()
        self.assertEqual(r.returncode,1,r.stderr)
        self.assertTrue(json.loads(r.stdout)["review_required"])

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_rule_types(self) -> None:
        for i,(rule,value) in enumerate([("contains","yes"),("prefix","start"),("suffix","\n"),("json-key","name")]):
            r=self.learn(expected=f"rule {i}",actual="bad",rule=rule,value=value)
            self.assertEqual(r.returncode,0,r.stderr)

    def test_task_anchor_blocks_before_worker(self) -> None:
        self.learn(rule=None)
        anchor = self.root/"anchor.json"
        self.assertEqual(self.call("checkpoint","save","--checkpoint",anchor).returncode,0)
        (self.store/"events.jsonl").write_text("",encoding="utf-8")
        marker = self.root/"ran"
        worker = self.worker(f"from pathlib import Path; Path({str(marker)!r}).touch()")
        r = self.call("task","--scope","project:demo","--task","answer","--anchor",anchor,
                      "--",sys.executable,worker)
        self.assertEqual(r.returncode,2)
        self.assertFalse(marker.exists())

    def test_task_anchor_detects_worker_truncation(self) -> None:
        # A worker can be malicious; do not trust stdout alone.
        self.assertEqual(self.call("checkpoint","save","--checkpoint",self.root/"empty.json").returncode,0)
        # Establish a nonempty checkpoint with an out-of-scope open lesson.
        r = self.call("learn","--scope","project:other","--expected","rule","--actual","bad")
        self.assertEqual(r.returncode,1)
        anchor=self.root/"anchor.json"
        self.assertEqual(self.call("checkpoint","save","--checkpoint",anchor).returncode,0)
        worker=self.worker(f"from pathlib import Path; import json; Path({str(self.store/'events.jsonl')!r}).write_text(''); print(json.dumps({{'candidate':'answer'}}))")
        r=self.call("task","--scope","project:demo","--task","answer","--anchor",anchor,
                    "--",sys.executable,worker)
        self.assertEqual(r.returncode,2)
        self.assertEqual(r.stdout,"")

    def test_suggest_preserves_original_ids(self) -> None:
        first=json.loads(self.learn(expected="Do not overwrite configuration",actual="Configuration overwritten",rule=None).stdout)["id"]
        self.learn(expected="Use correct version",actual="Version wrong",rule=None)
        r=self.call("suggest","--scope","project:demo","--expected","Never overwrite configuration",
                    "--actual","Configuration overwritten")
        self.assertEqual(r.returncode,0,r.stderr)
        rows=json.loads(r.stdout)
        self.assertEqual(rows[0]["id"],first)
        self.assertGreater(rows[0]["score"],0)
        self.assertEqual(len(json.loads(self.call("recall","--scope","project:demo").stdout)),2)

    def test_worker_cannot_clear_ledger_without_anchor(self) -> None:
        r=self.call("learn","--scope","project:elsewhere","--expected","a","--actual","b")
        self.assertEqual(r.returncode,1)
        worker=self.worker(f"from pathlib import Path; import json; Path({str(self.store/'events.jsonl')!r}).write_text(''); print(json.dumps({{'candidate':'unreviewed'}}))")
        r=self.task(worker)
        self.assertEqual(r.returncode,2)
        self.assertEqual(r.stdout,"")
        self.assertIn("ledger changed",r.stderr)

    def test_audit_missing_file_fails(self) -> None:
        r=self.call("audit","--scope","project:demo","--artifact",self.root/"missing")
        self.assertEqual(r.returncode,2)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_revise_open_lesson_in_place(self) -> None:
        r=self.learn(rule=None)
        lid=json.loads(r.stdout)["id"]
        r=self.call("revise",lid,"--rule","forbid","--value","BAD")
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout)["id"],lid)
        rows=json.loads(self.call("recall","--scope","project:demo").stdout)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["repeats"],0)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_audit_returns_hash_and_blocked_id(self) -> None:
        import hashlib
        lid=json.loads(self.learn().stdout)["id"]
        p=self.root/"candidate"
        p.write_text("BAD",encoding="utf-8")
        r=self.call("audit","--scope","project:demo","--artifact",p)
        self.assertEqual(r.returncode,1,r.stderr)
        result=json.loads(r.stdout)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["blocked_ids"],[lid])
        self.assertEqual(result["sha256"],hashlib.sha256(b"BAD").hexdigest())
        p.write_text("good",encoding="utf-8")
        r=self.call("audit","--scope","project:demo","--artifact",p)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertTrue(json.loads(r.stdout)["allowed"])

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_control_mutation_requires_explicit_revision(self) -> None:
        lid=json.loads(self.learn().stdout)["id"]
        checker=next((self.store/"controls").rglob("checker.py"))
        checker.write_text(checker.read_text()+"\n# unauthorized modification\n",encoding="utf-8")
        p=self.root/"candidate"
        p.write_text("good",encoding="utf-8")
        r=self.call("audit","--scope","project:demo","--artifact",p)
        self.assertEqual(r.returncode,1,r.stderr)
        self.assertIn(lid,json.loads(r.stdout)["unverified_ids"])

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_unicode_case_and_length_rules(self) -> None:
        for i,(rule,value,good,bad) in enumerate([
                ("contains-ci","STRASSE","Straße","Street"),
                ("forbid-ci","BAD","good","ＢＡＤ"),
                ("min-chars","3","abc","ab"),
                ("max-chars","3","abc","abcd")]):
            scope=f"project:rule{i}"
            r=self.call("learn","--scope",scope,"--expected",f"rule {i}","--actual","bad",
                        "--rule",rule,"--value",value)
            self.assertEqual(r.returncode,0,r.stderr)
            p=self.root/"candidate"
            for text,code in [(good,0),(bad,1)]:
                p.write_text(text,encoding="utf-8")
                r=self.call("audit","--scope",scope,"--artifact",p)
                self.assertEqual(r.returncode,code,r.stderr)

    def test_invalid_length_rules_fail_without_learning(self) -> None:
        r=self.learn(rule="max-chars",value="99999")
        self.assertEqual(r.returncode,2)
        self.assertFalse((self.store/"events.jsonl").exists())

    def test_attempt_bound(self) -> None:
        worker=self.worker("raise RuntimeError('must not execute')")
        self.assertEqual(self.task(worker,attempts=6).returncode,2)


if __name__ == "__main__":
    unittest.main()
