"""Exercise the documented Hermes hook contract with real Lesson-Gate subprocesses."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from test_lesson_gate import SANDBOX_AVAILABLE

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("lesson_gate_hermes", ROOT / "integrations/hermes/__init__.py")
if SPEC is None:
    raise ImportError("the Hermes plugin adapter has no import spec")
LOADER = SPEC.loader
if LOADER is None:
    raise ImportError("the Hermes plugin adapter has no loader")
plugin = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(plugin)


class HermesTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name) / "ledger"
        env = patch.dict(os.environ, LESSON_GATE_ROOT=str(ROOT), LESSON_GATE_HOME=str(self.store),
                         LESSON_GATE_SCOPES='["project:hermes"]', LESSON_GATE_PYTHON=sys.executable)
        env.start()
        self.addCleanup(env.stop)

    def learn(self) -> None:
        r = subprocess.run([sys.executable,str(ROOT/"skill/scripts/lesson_agent.py"),
                            "learn","--scope","project:hermes","--expected","No BAD",
                            "--actual","BAD appeared","--rule","forbid","--value","BAD"],
                           check=False, capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr)

    def test_registration_holds_stream(self) -> None:
        class Context:
            def __init__(self) -> None:
                self.hooks: dict[str, tuple[Any, dict[str, Any]]] = {}
            def register_hook(self, name: str, callback: Any, **kwargs: Any) -> None:
                self.hooks[name]=(callback,kwargs)
        ctx=Context()
        plugin.register(ctx)
        self.assertEqual(set(ctx.hooks),{"pre_llm_call","post_tool_call","transform_llm_output"})
        self.assertTrue(ctx.hooks["transform_llm_output"][1]["hold_stream"])

    def test_empty_ledger_passes(self) -> None:
        self.assertIn("context",plugin.pre_llm_call())
        self.assertIsNone(plugin.transform_llm_output("candidate"))

    def test_error_capture_is_persistent_and_redacted(self) -> None:
        plugin.post_tool_call(status="error",tool_name="terminal",args={"command":"PRIVATE"},
                              result="SECRET",error_message="PRIVATE_ERROR")
        rows=json.loads(plugin.invoke(True,["recall","--scope","project:hermes"])[1])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["status"],"open")
        self.assertEqual(plugin.transform_llm_output("candidate"),plugin.NOTICE)
        self.assertNotIn("PRIVATE", (self.store/"events.jsonl").read_text())
        self.assertNotIn("SECRET", (self.store/"events.jsonl").read_text())

    def test_success_and_blocked_tool_not_recorded(self) -> None:
        plugin.post_tool_call(status="ok",tool_name="terminal")
        plugin.post_tool_call(status="blocked",tool_name="terminal")
        self.assertFalse((self.store/"events.jsonl").exists())

    @unittest.skipUnless(SANDBOX_AVAILABLE,"Linux sandbox required")
    def test_rule_recall_and_actual_final_output(self) -> None:
        self.learn()
        self.assertIn("No BAD",plugin.pre_llm_call()["context"])
        self.assertEqual(plugin.transform_llm_output("BAD"),plugin.NOTICE)
        self.assertIsNone(plugin.transform_llm_output("corrected"))
        rows=json.loads(plugin.invoke(True,["recall","--scope","project:hermes"])[1])
        self.assertEqual(rows[0]["blocked_attempts"],1)

    def test_configuration_and_subprocess_failure_withhold(self) -> None:
        with patch.dict(os.environ,LESSON_GATE_ROOT="/not/a/repository"):
            self.assertEqual(plugin.pre_llm_call()["action"],"block")
            self.assertEqual(plugin.transform_llm_output("candidate"),plugin.NOTICE)
        with patch.object(plugin,"invoke",side_effect=subprocess.TimeoutExpired("test",1)):
            self.assertEqual(plugin.transform_llm_output("candidate"),plugin.NOTICE)

    def test_scope_isolation(self) -> None:
        plugin.post_tool_call(status="error",tool_name="terminal")
        with patch.dict(os.environ,LESSON_GATE_SCOPES='["project:other"]'):
            self.assertIsNone(plugin.transform_llm_output("candidate"))

    def test_old_hook_api_does_not_fall_back_to_streaming(self) -> None:
        class OldContext:
            def register_hook(self, name: str, callback: Any) -> None:
                pass
        with self.assertRaises(TypeError):
            plugin.register(OldContext())


if __name__ == "__main__":
    unittest.main()
