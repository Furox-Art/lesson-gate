import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_lesson_gate import SANDBOX_AVAILABLE

AGENT = Path(__file__).resolve().parents[1] / "skill/scripts/lesson_agent.py"


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = self.root / "ledger"

    def call(self, *args, **kwargs):
        return subprocess.run([sys.executable, str(AGENT), "--store", str(self.store),
                               *map(str,args)], text=True, capture_output=True, **kwargs)

    def learn(self, expected="No forbidden marker", actual="Forbidden marker present", rule="forbid", value="BAD"):
        args = ["learn","--scope","project:demo","--expected",expected,"--actual",actual]
        if rule:
            args.extend(["--rule",rule,"--value",value])
        return self.call(*args)

    def worker(self, source):
        p = self.root / "worker.py"
        p.write_text(source,encoding="utf-8")
        return p

    def task(self, worker, attempts=3):
        return self.call("task","--scope","project:demo","--task","prepare answer",
                         "--attempts",str(attempts),"--",sys.executable,str(worker))

    def test_unstructured_lesson_is_persisted_but_not_claimed_learned(self):
        result = self.learn(rule=None)
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"],"open")
        recall = self.call("recall","--scope","project:demo")
        self.assertEqual(json.loads(recall.stdout)[0]["status"],"open")

    def test_open_lesson_blocks_worker(self):
        self.learn(rule=None)
        worker = self.worker("raise RuntimeError('must not run')")
        r = self.task(worker)
        self.assertEqual(r.returncode,1)
        self.assertIn("start BLOCKED",r.stderr)

    def test_recall_ranks_without_merging_and_excludes_other_scope(self):
        self.learn(expected="Check release version",actual="old version",rule=None)
        self.learn(expected="Check file layout",actual="bad layout",rule=None)
        r=self.call("recall","--scope","project:demo","--query","RELEASE version")
        rows=json.loads(r.stdout)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["rule"],"Check release version")
        self.assertGreater(rows[0]["match"],rows[1]["match"])
        self.assertEqual(json.loads(self.call("recall","--scope","project:elsewhere").stdout),[])

    def test_worker_failure_persists_without_raw_output(self):
        worker=self.worker("print('SECRET_PAYLOAD'); raise SystemExit(7)")
        r=self.task(worker)
        self.assertEqual(r.returncode,1)
        self.assertEqual(r.stdout,"")
        events=(self.store/"events.jsonl").read_text()
        self.assertIn("candidate worker exits 7",events)
        self.assertNotIn("SECRET_PAYLOAD",events)

    def test_invalid_worker_response_persists(self):
        r=self.task(self.worker("print('not json')"))
        self.assertEqual(r.returncode,1)
        self.assertEqual(r.stdout,"")
        self.assertIn("invalid worker response",(self.store/"events.jsonl").read_text())

    def test_checkpoint_detects_truncation_and_allows_append(self):
        self.learn(rule=None)
        anchor=self.root/"anchor.json"
        self.assertEqual(self.call("checkpoint","save","--checkpoint",anchor).returncode,0)
        self.learn(expected="second",actual="bad",rule=None)
        self.assertEqual(self.call("checkpoint","check","--checkpoint",anchor).returncode,0)
        self.assertEqual(self.call("checkpoint","save","--checkpoint",anchor).returncode,0)
        (self.store/"events.jsonl").write_text("",encoding="utf-8")
        self.assertEqual(self.call("checkpoint","check","--checkpoint",anchor).returncode,2)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_auto_control_and_repair_loop_across_processes(self):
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
    def test_retry_budget_and_no_leak(self):
        self.assertEqual(self.learn().returncode,0)
        worker=self.worker("import json; print(json.dumps({'candidate':'BAD'}))")
        r=self.task(worker,attempts=2)
        self.assertEqual(r.returncode,1,r.stderr)
        self.assertEqual(r.stdout,"")
        self.assertEqual(json.loads(self.call("recall","--scope","project:demo").stdout)[0]["blocked_attempts"],2)

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_escaped_repeat_does_not_silently_recertify(self):
        self.assertEqual(self.learn().returncode,0)
        r=self.learn()
        self.assertEqual(r.returncode,1,r.stderr)
        self.assertTrue(json.loads(r.stdout)["review_required"])

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_rule_types(self):
        for i,(rule,value) in enumerate([("contains","yes"),("prefix","start"),("suffix","\n"),("json-key","name")]):
            r=self.learn(expected=f"rule {i}",actual="bad",rule=rule,value=value)
            self.assertEqual(r.returncode,0,r.stderr)

    def test_task_anchor_blocks_before_worker(self):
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

    def test_task_anchor_detects_worker_truncation(self):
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

    def test_attempt_bound(self):
        worker=self.worker("raise RuntimeError('must not execute')")
        self.assertEqual(self.task(worker,attempts=6).returncode,2)


if __name__ == "__main__":
    unittest.main()
