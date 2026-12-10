#!/usr/bin/env python3
"""Host-owned adapter for persistent lessons and bounded candidate repair."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import lesson_gate as lg

MAX_BYTES = 1024 * 1024
RULE_TYPES = ("contains", "forbid", "prefix", "suffix", "json-key", "contains-ci", "forbid-ci", "min-chars", "max-chars")
CHECKER = '''import json, pathlib, sys, unicodedata
RULE = %s
try:
    text = pathlib.Path(sys.argv[1]).read_bytes().decode("utf-8")
except UnicodeError:
    raise SystemExit(1)
kind, value = RULE["kind"], RULE["value"]
if kind == "contains":
    ok = value in text
elif kind == "forbid":
    ok = value not in text
elif kind in ("contains-ci", "forbid-ci"):
    norm = lambda t: unicodedata.normalize("NFKC", t).casefold()
    ok = norm(value) in norm(text)
    if kind == "forbid-ci":
        ok = not ok
elif kind == "min-chars":
    ok = len(text) >= int(value)
elif kind == "max-chars":
    ok = len(text) <= int(value)
elif kind == "prefix":
    ok = text.startswith(value)
elif kind == "suffix":
    ok = text.endswith(value)
elif kind == "json-key":
    try:
        obj = json.loads(text)
        ok = isinstance(obj, dict) and value in obj
    except ValueError:
        ok = False
else:
    raise SystemExit(2)
raise SystemExit(0 if ok else 1)
'''


def rule_files(kind: str | None, value: str | None) -> list[str]:
    if kind not in RULE_TYPES or not isinstance(value, str) or not value or len(value) > 4096:
        raise lg.LedgerError("rule requires a supported kind and nonempty value (max 4096 characters)")
    if kind in ("min-chars", "max-chars"):
        if not re.fullmatch(r"[1-9][0-9]{0,3}", value) or int(value) > 4096:
            raise lg.LedgerError("length rule requires an integer from 1 to 4096")
        n = int(value)
        good, bad = ("x"*n, "x"*(n-1)) if kind == "min-chars" else ("x"*n, "x"*(n+1))
    elif kind in ("forbid", "forbid-ci"):
        good, bad = "", value
    elif kind == "json-key":
        good, bad = json.dumps({value: True}), "{}"
    else:
        good, bad = value, ""
    # Generated code uses only a fixed template and a Python literal, never model code.
    return [CHECKER % repr({"kind": kind, "value": value}), good, bad]


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def lesson_id(args: argparse.Namespace) -> str:
    kind, value = lg.parse_scope(args.scope)
    return lg.compute_id(kind, value, args.category, args.expected, args.actual)


def gate(args: argparse.Namespace, phase: str, artifact: str | None = None) -> int:
    with contextlib.redirect_stdout(sys.stderr):
        return lg.cmd_gate(argparse.Namespace(
            store=str(args.store), scope=args.scope, phase=phase,
            timeout=args.timeout, trusted_execution=False, artifact=artifact))


def learn(args: argparse.Namespace) -> dict[str, Any]:
    store = args.store
    lid = lesson_id(args)
    if (args.rule is None) != (args.value is None):
        raise lg.LedgerError("--rule and --value must be supplied together")
    files = rule_files(args.rule, args.value) if args.rule else None
    if not lg.normalize_text(args.expected) or not lg.normalize_text(args.actual):
        raise lg.LedgerError("expected and actual must be nonempty")
    with lg.ledger_lock(store), contextlib.redirect_stdout(sys.stderr):
        existing = lg.fold(lg.load_events(store))
        lg.cmd_add(argparse.Namespace(scope=args.scope, trigger=args.trigger,
            category=args.category, expected=args.expected, actual=args.actual,
            evidence="", keywords=args.keywords, store=str(store), dry_run=False))
        if files is None:
            return {"id": lid, "status": lg.fold(lg.load_events(store))[lid]["status"]}
        return install_control(args, lid, files, existing.get(lid))


def install_control(args: argparse.Namespace, lid: str, files: list[str], previous: dict[str, Any] | None) -> dict[str, Any]:
    store = args.store
    revision = hashlib.sha256(lg.canonical(files).encode()).hexdigest()
    root = store / "controls" / lid / revision
    paths = [root / name for name in ("checker.py", "good.txt", "bad.txt")]
    current = lg.fold(lg.load_events(store))[lid]
    # An escaped recurrence requires a genuinely different control.
    if current["needs_review"] and previous and previous["check"] and previous["check"].get("control_hash") == lg.control_hash([x.encode() for x in files]):
        return {"id": lid, "status": "promoted", "review_required": True}
    for path, content in zip(paths, files):
        atomic_write(path, content.encode("utf-8"))
    lg.cmd_promote(argparse.Namespace(id=lid, positive=shlex.join([sys.executable,str(paths[0]),str(paths[1])]),
        negative=shlex.join([sys.executable,str(paths[0]),str(paths[2])]), cwd=str(root),
        target="output", store=str(store), dry_run=False))
    lg.cmd_verify(argparse.Namespace(store=str(store), scope=[args.scope], dry_run=False,
        timeout=args.timeout, trusted_execution=False))
    row = lg.fold(lg.load_events(store))[lid]
    return {"id": lid, "status": row["status"], "review_required": row["needs_review"]}


def revise(args: argparse.Namespace) -> dict[str, Any]:
    files = rule_files(args.rule, args.value)
    with lg.ledger_lock(args.store), contextlib.redirect_stdout(sys.stderr):
        rows = lg.fold(lg.load_events(args.store))
        if args.id not in rows:
            raise lg.LedgerError("unknown lesson ID")
        row = rows[args.id]
        scope = row["lesson"]["scope"]
        args.scope = f"{scope['kind']}:{scope['value']}"
        return install_control(args, args.id, files, row)


def normalized_tokens(text: str) -> set[str]:
    return set(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def memory(store: Path, scopes: list[str] | None, query: str = "") -> list[dict[str, Any]]:
    rows = lg.scoped_rows(lg.fold(lg.load_events(store)), scopes)
    q = normalized_tokens(query)
    result: list[dict[str, Any]] = []
    for lid, row in sorted(rows.items()):
        lesson = row["lesson"]
        terms = normalized_tokens(lesson["expected"] + " " + " ".join(lesson["keywords"]))
        score = len(q & terms) / len(q | terms) if q and terms else 0.0
        result.append({"id":lid, "scope":lesson["scope"], "category":lesson["category"],
            "rule":lesson["expected"], "status":row["status"], "repeats":row["repeats"],
            "blocked_attempts":row["blocked_attempts"], "review_required":row["needs_review"],
            "match":round(score, 4)})
    return sorted(result, key=lambda item: (-item["match"], item["id"]))


def suggest(args: argparse.Namespace) -> list[dict[str, Any]]:
    rows = lg.scoped_rows(lg.fold(lg.load_events(args.store)), args.scope)
    def similarity(a: str, b: str) -> float:
        left, right = normalized_tokens(a), normalized_tokens(b)
        return len(left & right) / len(left | right) if left and right else 0.0
    results: list[dict[str, Any]] = []
    for lid, row in rows.items():
        lesson = row["lesson"]
        if args.category and lesson["category"] != args.category:
            continue
        expected = similarity(args.expected, lesson["expected"])
        actual = similarity(args.actual, lesson["actual"])
        score = (expected + actual) / 2
        if score > 0:
            results.append({"id":lid, "expected":lesson["expected"], "actual":lesson["actual"],
                            "scope":lesson["scope"],"status":row["status"],
                            "score":round(score,4)})
    return sorted(results,key=lambda item:(-item["score"],item["id"]))[:10]


def ledger_digest(store: Path) -> str:
    path = lg.events_path(store)
    digest = hashlib.sha256()
    if path.exists():
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
    return digest.hexdigest()


def audit(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    # Test a private byte snapshot and return its digest to the trusted host.
    if not args.artifact.is_file():
        raise lg.LedgerError("candidate artifact must be a file")
    with args.artifact.open("rb") as f:
        payload = f.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024:
        raise lg.LedgerError("candidate artifact exceeds 16 MiB")
    with tempfile.TemporaryDirectory(prefix="lesson-audit-") as directory:
        staged = Path(directory) / "candidate"
        staged.write_bytes(payload)
        with lg.ledger_lock(args.store):
            if args.anchor:
                check_prefix(args.store,args.anchor,require=True)
            before = {r["id"]:r["blocked_attempts"] for r in memory(args.store,args.scope)}
            code = gate(args,"delivery",str(staged))
            rows = memory(args.store,args.scope)
            return code, {"allowed":code==0, "sha256":hashlib.sha256(payload).hexdigest(),
                          "blocked_ids":[r["id"] for r in rows if r["blocked_attempts"]>before.get(r["id"],0)],
                          "unverified_ids":[r["id"] for r in rows if r["status"]!="verified"]}


def read_candidate(path: Path) -> str:
    with path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise lg.LedgerError("worker response exceeds 1 MiB")
    try:
        obj = json.loads(raw, object_pairs_hook=lg.unique_object)
    except RecursionError as exc:
        raise lg.LedgerError("worker response nesting exceeds the supported depth") from exc
    if not isinstance(obj, dict) or set(obj) != {"candidate"} or not isinstance(obj["candidate"], str):
        raise lg.LedgerError("worker must return one JSON object containing candidate string")
    candidate: str = obj["candidate"]
    return candidate


def record_worker_failure(args: argparse.Namespace, reason: str, expected_ledger: str) -> None:
    with lg.ledger_lock(args.store), contextlib.redirect_stdout(sys.stderr):
        if ledger_digest(args.store) != expected_ledger:
            raise lg.LedgerError("ledger changed while worker ran")
        lg.cmd_add(argparse.Namespace(scope=args.scope[0], trigger="command_failure",
            category="other", expected="candidate worker returns a valid response",
            actual=reason, evidence="", keywords="", store=str(args.store), dry_run=False))


def task(args: argparse.Namespace) -> int:
    command = args.worker[1:] if args.worker and args.worker[0] == "--" else args.worker
    if not command:
        raise lg.LedgerError("task requires an explicitly configured candidate worker")
    if not 1 <= args.attempts <= 5:
        raise lg.LedgerError("attempts must be between 1 and 5")
    if len(args.task.encode()) > MAX_BYTES:
        raise lg.LedgerError("task exceeds 1 MiB")
    with lg.ledger_lock(args.store):
        if args.anchor:
            check_prefix(args.store, args.anchor, require=True)
        if gate(args, "start") != 0:
            return 1
        rules = memory(args.store, args.scope, args.task)
        expected_ledger = ledger_digest(args.store)
    feedback: list[dict[str, str]] = []
    for attempt in range(1, args.attempts + 1):
        request = lg.canonical({"task":args.task, "rules":rules, "attempt":attempt,
                                "feedback":feedback}).encode("utf-8")
        if len(request) > MAX_BYTES:
            raise lg.LedgerError("worker request exceeds 1 MiB")
        with tempfile.TemporaryDirectory(prefix="lesson-agent-") as d:
            root = Path(d)
            response, candidate = root/"response", root/"candidate"
            try:
                with response.open("wb") as output:
                    result = subprocess.run(command, input=request, stdout=output, stderr=subprocess.DEVNULL,
                                            timeout=args.worker_timeout, check=False, shell=False)
            except (OSError, subprocess.TimeoutExpired):
                record_worker_failure(args, "worker failed to start or timed out", expected_ledger)
                print("worker failed or timed out; no automatic retry", file=sys.stderr)
                return 1
            if result.returncode != 0:
                record_worker_failure(args, f"candidate worker exits {result.returncode}", expected_ledger)
                return 1
            try:
                text = read_candidate(response)
            except (ValueError, lg.LedgerError):
                record_worker_failure(args, "invalid worker response", expected_ledger)
                return 1
            candidate.write_bytes(text.encode("utf-8"))
            with lg.ledger_lock(args.store):
                if ledger_digest(args.store) != expected_ledger:
                    raise lg.LedgerError("ledger changed while worker ran; retry from a fresh host session")
                if args.anchor:
                    check_prefix(args.store, args.anchor, require=True)
                before = {r["id"]:r["blocked_attempts"] for r in memory(args.store,args.scope)}
                code = gate(args, "delivery", str(candidate))
                if code == 0:
                    sys.stdout.write(text)
                    sys.stdout.flush()
                    return 0
                rules = memory(args.store,args.scope,args.task)
                feedback = [{"id":r["id"],"rule":r["rule"]} for r in rules
                            if r["blocked_attempts"] > before.get(r["id"],0)]
                if not feedback or any(r["status"] != "verified" for r in rules):
                    return 1
                expected_ledger = ledger_digest(args.store)
            print(f"candidate {attempt} rejected; repair requested", file=sys.stderr)
    return 1


def check_prefix(store: Path, path: Path, require: bool) -> dict[str, Any]:
    path = path.resolve()
    if path.is_relative_to(store.resolve()):
        raise lg.LedgerError("checkpoint must be outside the ledger directory")
    lg.load_events(store)
    ledger = lg.events_path(store)
    expected_size: int | None = None
    expected_sha: Any = None
    if path.exists():
        with path.open("rb") as handle:
            raw = handle.read(1048576 + 1)
        if len(raw) > 1048576:
            raise lg.LedgerError("invalid trusted checkpoint")
        try:
            old = json.loads(raw.decode("utf-8"), object_pairs_hook=lg.unique_object)
        except (ValueError, RecursionError) as exc:
            raise lg.LedgerError("invalid trusted checkpoint") from exc
        if not isinstance(old, dict) or set(old) != {"bytes","sha256"}:
            raise lg.LedgerError("invalid trusted checkpoint")
        expected_size = old["bytes"]
        expected_sha = old["sha256"]
        if type(expected_size) is not int or expected_size < 0:
            raise lg.LedgerError("ledger differs from trusted checkpoint")
    elif require:
        raise lg.LedgerError("trusted checkpoint missing")
    # Stream the ledger once: total size, full digest, and the trusted
    # prefix digest are all computed without holding the file in memory.
    full = hashlib.sha256()
    prefix = hashlib.sha256()
    total = 0
    remaining = expected_size or 0
    if ledger.exists():
        with ledger.open("rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                full.update(chunk)
                if remaining > 0:
                    part = chunk[:remaining]
                    prefix.update(part)
                    remaining -= len(part)
    if expected_size is not None and (
            expected_size > total or prefix.hexdigest() != expected_sha):
        raise lg.LedgerError("ledger differs from trusted checkpoint")
    return {"bytes": total, "sha256": full.hexdigest()}


def checkpoint(args: argparse.Namespace) -> dict[str, Any]:
    # The host must keep this outside the worker's write boundary.
    path = args.checkpoint.resolve()
    with lg.ledger_lock(args.store):
        state = check_prefix(args.store, path, require=args.action == "check")
        if args.action == "save":
            atomic_write(path, lg.canonical(state).encode())
    return {"integrity":"ok", "bytes":state["bytes"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", default=None)
    parser.add_argument("--timeout", type=int, default=30)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("learn")
    p.add_argument("--scope", required=True)
    p.add_argument("--category", choices=lg.CATEGORIES, default="other")
    p.add_argument("--trigger", choices=lg.TRIGGERS, default="correction")
    p.add_argument("--expected", required=True)
    p.add_argument("--actual", required=True)
    p.add_argument("--keywords", default="")
    p.add_argument("--rule", choices=RULE_TYPES)
    p.add_argument("--value")
    p = sub.add_parser("revise")
    p.add_argument("id")
    p.add_argument("--rule", choices=RULE_TYPES, required=True)
    p.add_argument("--value", required=True)
    p = sub.add_parser("suggest")
    p.add_argument("--scope", action="append", required=True)
    p.add_argument("--category", choices=lg.CATEGORIES)
    p.add_argument("--expected", required=True)
    p.add_argument("--actual", required=True)
    p = sub.add_parser("audit")
    p.add_argument("--scope", action="append", required=True)
    p.add_argument("--artifact", type=Path, required=True)
    p.add_argument("--anchor", type=Path)
    p = sub.add_parser("recall")
    p.add_argument("--scope", action="append", required=True)
    p.add_argument("--query", default="")
    p = sub.add_parser("task")
    p.add_argument("--scope", action="append", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--worker-timeout", type=int, default=120)
    p.add_argument("--anchor", type=Path, help="required trusted checkpoint prefix, checked before generation and delivery")
    p.add_argument("worker", nargs=argparse.REMAINDER)
    p = sub.add_parser("checkpoint")
    p.add_argument("action", choices=("save","check"))
    p.add_argument("--checkpoint", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.store = lg.resolve_store(args.store).resolve()
        if not lg._valid_timeout(args.timeout) or not lg._valid_timeout(getattr(args, "worker_timeout", 1)):
            raise lg.LedgerError("timeouts must be positive")
        if args.command == "task":
            return task(args)
        if args.command == "audit":
            code, audit_result = audit(args)
            print(lg.canonical(audit_result))
            return code
        if args.command == "learn":
            result: Any = learn(args)
        elif args.command == "revise":
            result = revise(args)
        elif args.command == "suggest":
            with lg.ledger_lock(args.store):
                result = suggest(args)
        elif args.command == "checkpoint":
            result = checkpoint(args)
        else:
            with lg.ledger_lock(args.store):
                result = memory(args.store,args.scope,args.query)
        print(lg.canonical(result))
        return 1 if args.command in ("learn","revise") and result["status"] != "verified" else 0
    except (lg.LedgerError, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"lesson-agent: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
