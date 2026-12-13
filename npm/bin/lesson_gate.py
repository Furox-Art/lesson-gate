#!/usr/bin/env python3
"""lesson-gate: a deterministic mistake ledger.

A lesson is not learned because it was written down. It is learned only when
an executable check proves it: the positive command exits 0 and the negative
fixture exits non-zero.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import selectors
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
VERSION = "0.6.2"

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_ERROR = 2

_MAX_LEDGER_LINE_CHARS = 16 * 1024 * 1024
_MAX_CHECK_FILE_BYTES = 16 * 1024 * 1024
_MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
_MAX_TIMEOUT_SECONDS = 3600


def _valid_timeout(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        return 0 < value <= _MAX_TIMEOUT_SECONDS
    return math.isfinite(value) and 0 < value <= _MAX_TIMEOUT_SECONDS


def _timeout_arg(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid timeout value: {text!r}") from exc
    if not 0 < value <= _MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(
            f"timeout must be between 1 and {_MAX_TIMEOUT_SECONDS} seconds")
    return value

TRIGGERS = ("correction", "command_failure", "ci_failure", "self_audit")
SCOPE_KINDS = ("user", "project", "repo")
CATEGORIES = (
    "unverified_claim",
    "overwrite",
    "guessed_value",
    "ignored_instruction",
    "broken_output",
    "missing_test",
    "scope_creep",
    "other",
)
STATUS_ORDER = {"open": 0, "promoted": 1, "verified": 2}


class LedgerError(Exception):
    pass


def now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def normalize_text(text: str) -> str:
    return " ".join(str(text).split())


def compute_id(scope_kind: str, scope_value: str, category: str, expected: str, actual: str) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "scope": {"kind": scope_kind, "value": scope_value},
        "category": category,
        "expected": normalize_text(expected),
        "actual": normalize_text(actual),
    }
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def compute_signature(category: str, expected: str) -> str:
    material = category + "\n" + normalize_text(expected)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def resolve_store(store_arg: str | None) -> Path:
    if store_arg:
        return Path(store_arg).expanduser()
    env = os.environ.get("LESSON_GATE_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".qoder" / "lesson-gate"


def events_path(store: Path) -> Path:
    return store / "events.jsonl"


def append_event(store: Path, event: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        print(f"dry-run: would append to {events_path(store)}: {canonical(event)}")
        return
    store.mkdir(parents=True, exist_ok=True)
    with open(events_path(store), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(canonical(event) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


@contextmanager
def ledger_lock(store: Path) -> Iterator[None]:
    store.mkdir(parents=True, exist_ok=True)
    with open(store / ".lock", "a+b") as handle:
        if sys.platform == "win32":
            import msvcrt
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            deadline = time.monotonic() + 180
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise LedgerError("ledger lock timeout")
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _reject_nul(value: Any) -> None:
    if isinstance(value, str):
        if "\x00" in value:
            raise LedgerError("nul character in ledger event")
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_nul(key)
            _reject_nul(item)
    elif isinstance(value, list):
        for item in value:
            _reject_nul(item)


def validate_event(e: Any, seen: set[str], checks: set[str]) -> None:
    def need(ok: bool, msg: str) -> None:
        if not ok:
            raise LedgerError(msg)
    def digest(x: Any) -> bool:
        return isinstance(x, str) and re.fullmatch(r"[0-9a-f]{64}", x) is not None
    def nonempty(x: Any) -> bool:
        return isinstance(x, str) and bool(x.strip())
    need(isinstance(e, dict), "event is not an object")
    _reject_nul(e)
    kind = e.get("kind")
    fields = {"lesson": {"signature","scope","trigger","category","expected","actual","evidence","keywords"},
              "repeat": set(), "blocked": set(), "check": {"positive","negative","cwd"},
              "proof": {"positive_exit","negative_exit","ok"}}
    need(isinstance(kind,str) and kind in fields, "unknown event kind")
    required = {"v","kind","at","id"} | fields[kind]
    need(required <= e.keys() <= required | ({"check_hash"} if kind == "proof" else {"control_hash", "target"} if kind == "check" else set()), "invalid fields")
    need(type(e["v"]) is int and e["v"] == SCHEMA_VERSION, "invalid version")
    need(isinstance(e["at"],str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",e["at"]) is not None, "invalid timestamp")
    try:
        datetime.strptime(e["at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise LedgerError("invalid timestamp") from exc
    lid=e["id"]
    need(digest(lid), "invalid id")
    if kind == "lesson":
        sc=e["scope"]
        need(lid not in seen, "duplicate lesson")
        need(isinstance(sc,dict) and set(sc)=={"kind","value"} and sc["kind"] in SCOPE_KINDS and nonempty(sc["value"]), "invalid scope")
        need(e["trigger"] in TRIGGERS and e["category"] in CATEGORIES, "invalid trigger/category")
        need(nonempty(e["expected"]) and nonempty(e["actual"]) and isinstance(e["evidence"],str), "invalid lesson text")
        need(isinstance(e["keywords"],list) and all(isinstance(x,str) for x in e["keywords"]), "invalid keywords")
        need(lid==compute_id(sc["kind"],sc["value"],e["category"],e["expected"],e["actual"]), "id mismatch")
        need(e["signature"]==compute_signature(e["category"],e["expected"]), "signature mismatch")
        seen.add(lid)
    else:
        need(lid in seen, "unknown lesson")
        if kind=="check":
            need(nonempty(e["positive"]) and nonempty(e["negative"]), "invalid commands")
            need(e["cwd"] is None or nonempty(e["cwd"]), "invalid cwd")
            if "control_hash" in e:
                need(digest(e["control_hash"]), "invalid control hash")
            if "target" in e:
                need(e["target"] in ("fixture", "output"), "invalid check target")
            checks.add(lid)
        elif kind=="proof":
            need(lid in checks, "proof without check")
            pos,neg=e["positive_exit"],e["negative_exit"]
            need(all(x is None or type(x) is int for x in (pos,neg)) and type(e["ok"]) is bool, "invalid proof types")
            if "check_hash" in e:
                need(digest(e["check_hash"]), "invalid check hash")
                need(not e["ok"] or (pos==0 and neg==1), "inconsistent proof")
            else:
                need(e["ok"]==(pos==0 and neg is not None and neg!=0), "inconsistent legacy proof")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise LedgerError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_events(store: Path) -> list[dict[str, Any]]:
    path = events_path(store)
    if not path.exists():
        return []
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    checks: set[str] = set()
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        number = 0
        try:
            while True:
                raw = handle.readline(_MAX_LEDGER_LINE_CHARS + 1)
                if not raw:
                    break
                number += 1
                if len(raw) > _MAX_LEDGER_LINE_CHARS:
                    raise LedgerError(
                        f"corrupt ledger at line {number}: line exceeds "
                        f"{_MAX_LEDGER_LINE_CHARS} characters")
                if not raw.endswith("\n"):
                    raise LedgerError(f"corrupt ledger at line {number}: missing LF terminator")
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    event = json.loads(raw, object_pairs_hook=unique_object)
                except (json.JSONDecodeError, ValueError, RecursionError) as exc:
                    raise LedgerError(f"corrupt ledger at line {number}: {exc}") from exc
                try:
                    validate_event(event, seen, checks)
                except LedgerError as exc:
                    raise LedgerError(f"corrupt ledger at line {number}: {exc}") from exc
                except UnicodeError as exc:
                    raise LedgerError(
                        f"corrupt ledger at line {number}: invalid Unicode text") from exc
                events.append(event)
        except UnicodeDecodeError as exc:
            raise LedgerError(f"corrupt ledger: {exc}") from exc
    return events


def fold(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    lessons: dict[str, dict[str, Any]] = {}
    repeats: Counter[str] = Counter()
    last_repeat: dict[str, int] = {}
    blocked: Counter[str] = Counter()
    checks: dict[str, tuple[int, dict[str, Any]]] = {}
    proofs: dict[str, tuple[int, dict[str, Any]]] = {}
    for index, event in enumerate(events):
        kind = event.get("kind")
        lesson_id = event.get("id")
        if kind == "lesson" and isinstance(lesson_id, str):
            lessons.setdefault(lesson_id, event)
        elif kind == "repeat" and isinstance(lesson_id, str):
            repeats[lesson_id] += 1
            last_repeat[lesson_id] = index
        elif kind == "blocked" and isinstance(lesson_id, str):
            blocked[lesson_id] += 1
        elif kind == "check" and isinstance(lesson_id, str):
            checks[lesson_id] = (index, event)
        elif kind == "proof" and isinstance(lesson_id, str):
            proofs[lesson_id] = (index, event)

    rows: dict[str, dict[str, Any]] = {}
    for lesson_id, lesson in lessons.items():
        check_entry = checks.get(lesson_id)
        proof_entry = proofs.get(lesson_id)
        needs_review = check_entry is not None and last_repeat.get(lesson_id, -1) > check_entry[0]
        if check_entry is None:
            status = "open"
        elif (
            not needs_review
            and proof_entry is not None
            and proof_entry[0] > check_entry[0]
            and proof_entry[1].get("ok") is True
            and proof_entry[1].get("check_hash") is not None
            and proof_entry[1]["check_hash"] == check_fingerprint(check_entry[1])
        ):
            status = "verified"
        else:
            status = "promoted"
        rows[lesson_id] = {
            "lesson": lesson,
            "check": check_entry[1] if check_entry else None,
            "proof": proof_entry[1] if proof_entry else None,
            "status": status,
            "repeats": repeats[lesson_id],
            "needs_review": needs_review,
            "blocked_attempts": blocked[lesson_id],
        }
    return rows


def parse_scope(text: str) -> tuple[str, str]:
    if ":" not in text:
        raise LedgerError("scope must be kind:value, e.g. user:global or repo:owner/name")
    kind, value = text.split(":", 1)
    kind = kind.strip()
    value = value.strip()
    if kind not in SCOPE_KINDS:
        raise LedgerError(f"unknown scope kind {kind!r}; use one of {', '.join(SCOPE_KINDS)}")
    if not value:
        raise LedgerError("scope value must not be empty")
    return kind, value


def split_command(command: str) -> list[str]:
    try:
        if os.name == "nt":
            # POSIX shlex eats backslashes (C:\tools\python.exe becomes
            # C:toolspython.exe). Parse non-posix (quotes kept, backslashes
            # literal), then strip one layer of surrounding quotes per token.
            parts = [
                part[1:-1]
                if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'"
                else part
                for part in shlex.split(command, posix=False)
            ]
        else:
            parts = shlex.split(command, posix=True)
    except ValueError as exc:
        raise LedgerError(f"cannot parse command {command!r}: {exc}") from exc
    if not parts:
        raise LedgerError("command must not be empty")
    return parts


def _read_bounded(path: Path) -> bytes:
    # Chunked reads: a single read(limit+1) request makes BufferedReader
    # allocate a limit-sized buffer, which is measurably slow (~30x) even
    # for tiny files on Windows. Same bytes, same cap semantics.
    chunks: list[bytes] = []
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_CHECK_FILE_BYTES:
                break
            chunks.append(chunk)
    if total > _MAX_CHECK_FILE_BYTES:
        raise LedgerError(
            f"checker input exceeds {_MAX_CHECK_FILE_BYTES} bytes: {path.name}")
    return b"".join(chunks)


def check_inputs(check: dict[str, Any]) -> list[Path]:
    pos, neg = split_command(check["positive"]), split_command(check["negative"])
    if any("\x00" in token for token in (*pos, *neg)):
        raise LedgerError("checker command contains a nul character")
    if len(pos) != 3 or len(neg) != 3 or pos[:2] != neg[:2] or pos[2] == neg[2]:
        raise LedgerError("use the same Python checker with distinct final fixture arguments")
    exe = shutil.which(pos[0])
    if not exe or Path(exe).resolve() != Path(sys.executable).resolve():
        raise LedgerError("checker must use the same Python interpreter as lesson-gate")
    base = Path(check.get("cwd") or os.getcwd())
    paths = [(base / arg).resolve() for arg in (pos[1], pos[2], neg[2])]
    if not all(p.is_file() for p in paths):
        raise LedgerError("checker and both fixtures must exist as files")
    if len(set(paths)) != 3 or _read_bounded(paths[1]) == _read_bounded(paths[2]):
        raise LedgerError("checker and fixtures must be distinct; fixture contents must differ")
    return paths


def control_hash(contents: list[bytes]) -> str:
    return hashlib.sha256(canonical([hashlib.sha256(data).hexdigest() for data in contents]).encode("utf-8")).hexdigest()


def check_material(check: dict[str, Any]) -> tuple[str, list[bytes]]:
    paths = check_inputs(check)
    contents = [_read_bounded(p) for p in paths]
    if contents[1] == contents[2]:
        raise LedgerError("fixture contents must differ")
    if "control_hash" in check and control_hash(contents) != check["control_hash"]:
        raise LedgerError("control files changed since promotion; explicit re-promotion required")
    material: dict[str, Any] = {"check": check, "files": [hashlib.sha256(data).hexdigest() for data in contents],
                "python": sys.version, "protocol": 2}
    return hashlib.sha256(canonical(material).encode("utf-8")).hexdigest(), contents


def check_fingerprint(check: dict[str, Any]) -> str | None:
    try:
        return check_material(check)[0]
    except (LedgerError, OSError, UnicodeError, ValueError, RecursionError):
        return None



def run_checker(paths: list[Path], fixture_index: int, timeout: float, trusted: bool) -> tuple[int | None, str]:
    if not _valid_timeout(timeout):
        return None, "invalid checker timeout"
    checker, fixture = paths[0], paths[fixture_index]
    exe = str(Path(sys.executable).resolve())
    if trusted:
        command = [sys.executable, "-I", str(checker), str(fixture)]
        env: dict[str, str] | None = None
        cwd: str | None = str(checker.parent)
    else:
        if sys.platform != "linux" or not shutil.which("bwrap"):
            return None, "sandbox unavailable: Linux bubblewrap required; use --trusted-execution only for trusted checks"
        runtime = [p for p in ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache") if Path(p).exists()]
        # GitHub Actions installs Python in a version-specific runtime directory.
        prefix = Path(sys.base_prefix).resolve()
        if prefix.is_relative_to("/opt/hostedtoolcache/Python") and Path(exe).is_relative_to(prefix):
            runtime.append(str(prefix))
        if not any(Path(exe).is_relative_to(p) for p in runtime):
            return None, "sandbox requires Python installed under a supported runtime path"
        command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                   "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--dir", "/work",
                   "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
                   "--setenv", "LANG", "C.UTF-8"]
        for path in runtime:
            command += ["--ro-bind", path, path]
        command += ["--ro-bind", str(checker), "/work/checker.py",
                    "--ro-bind", str(fixture), "/work/fixture",
                    "--chdir", "/work", "--", exe, "-I", "/work/checker.py", "/work/fixture"]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        cwd = None
    # stdout is discarded (only the exit code is evidence); stderr is spooled
    # to a temporary file capped by a watchdog so a flooding checker cannot
    # fill the host disk before the timeout.
    with tempfile.TemporaryFile(mode="w+b") as errlog:
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=errlog)
        except OSError as exc:
            return None, str(exc)
        stop_watch = threading.Event()

        def _watch() -> None:
            while not stop_watch.wait(0.2):
                try:
                    if errlog.tell() > 1024 * 1024:
                        process.kill()
                        return
                except (OSError, ValueError):
                    return

        watcher = threading.Thread(target=_watch, daemon=True)
        watcher.start()
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            stop_watch.set()
            return None, f"checker timed out after {timeout} seconds"
        stop_watch.set()
        errlog.seek(0, os.SEEK_END)
        err_size = errlog.tell()
        errlog.seek(max(0, err_size - 65536))
        stderr_text = errlog.read(min(err_size, 65536)).decode("utf-8", "replace")
    if stderr_text.startswith("bwrap:") or "Traceback (most recent call last):" in stderr_text:
        return None, stderr_text[-500:].strip()
    return code, stderr_text[-500:].strip()



def keyword_tokens(text: str) -> set[str]:
    return {token.casefold() for token in re.findall(r"[\w-]+", text, re.UNICODE)}


def cmd_add(args: argparse.Namespace) -> int:
    scope_kind, scope_value = parse_scope(args.scope)
    expected = normalize_text(args.expected)
    actual = normalize_text(args.actual)
    if not expected:
        raise LedgerError("--expected must not be empty")
    if not actual:
        raise LedgerError("--actual must not be empty")
    keywords = list(dict.fromkeys(
        item.strip().casefold() for item in args.keywords.split(",") if item.strip()))
    lesson_id = compute_id(scope_kind, scope_value, args.category, expected, actual)
    store = resolve_store(args.store)
    rows = fold(load_events(store))
    if lesson_id in rows:
        append_event(
            store,
            {"v": SCHEMA_VERSION, "kind": "repeat", "at": now_utc(), "id": lesson_id},
            args.dry_run,
        )
        print(f"repeat id={lesson_id} count={rows[lesson_id]['repeats'] + 1}")
        return EXIT_OK
    event: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "kind": "lesson",
        "at": now_utc(),
        "id": lesson_id,
        "signature": compute_signature(args.category, expected),
        "scope": {"kind": scope_kind, "value": scope_value},
        "trigger": args.trigger,
        "category": args.category,
        "expected": expected,
        "actual": actual,
        "evidence": args.evidence,
        "keywords": keywords,
    }
    append_event(store, event, args.dry_run)
    print(f"add id={lesson_id} status=open")
    return EXIT_OK


def cmd_promote(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = fold(load_events(store))
    if args.id not in rows:
        raise LedgerError(f"unknown lesson id: {args.id}")
    cwd = str(Path.cwd().resolve())
    if args.cwd:
        cwd_path = Path(args.cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            raise LedgerError(f"--cwd is not a directory: {cwd_path}")
        cwd = str(cwd_path)
    event: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "kind": "check",
        "at": now_utc(),
        "id": args.id,
        "positive": args.positive,
        "negative": args.negative,
        "cwd": cwd,
        "target": args.target,
    }
    _, contents = check_material(event)
    event["control_hash"] = control_hash(contents)
    previous = rows[args.id]
    if previous["needs_review"] and previous["check"].get("control_hash") == event["control_hash"]:
        raise LedgerError("recurrence requires a revised checker or fixture; unchanged control rejected")
    append_event(store, event, args.dry_run)
    print(f"promote id={args.id} status=promoted")
    return EXIT_OK


def scoped_rows(rows: dict[str, dict[str, Any]], scopes: list[str] | None) -> dict[str, dict[str, Any]]:
    requested = [parse_scope(scope) for scope in scopes or []]
    return {lid: row for lid, row in rows.items()
            if not requested or row["lesson"]["scope"]["kind"] == "user"
            or (row["lesson"]["scope"]["kind"], row["lesson"]["scope"]["value"]) in requested}


def cmd_verify(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = scoped_rows(fold(load_events(store)), getattr(args, "scope", None))
    checks = sorted(
        ((lesson_id, row) for lesson_id, row in rows.items() if row["check"] is not None),
        key=lambda item: item[0],
    )
    if not checks:
        print("verify: no checks registered")
        return EXIT_OK
    if args.dry_run:
        for lesson_id, row in checks:
            check = row["check"]
            print(
                f"dry-run: would verify id={lesson_id} "
                f"positive={check['positive']!r} negative={check['negative']!r}"
            )
        print("dry-run: no commands executed, no proof written")
        return EXIT_OK

    results: list[tuple[str, int | None, int | None, bool, str | None]] = []
    failures = 0
    for lesson_id, row in checks:
        check = row["check"]
        if row["needs_review"]:
            print(f"FAIL id={lesson_id} recurrence requires revised control and promotion")
            failures += 1
            results.append((lesson_id, None, None, False, None))
            continue
        fingerprint: str | None = None
        try:
            fingerprint, contents = check_material(check)
            # Run both tests against an immutable-in-intent snapshot, not changing host inputs.
            with tempfile.TemporaryDirectory(prefix="lesson-gate-check-") as temp:
                root = Path(temp)
                checker, fixture = root / "checker.py", root / "fixture"
                checker.write_bytes(contents[0])
                fixture.write_bytes(contents[1])
                positive_exit, positive_error = run_checker([checker, fixture], 1, args.timeout, args.trusted_execution)
                checker.write_bytes(contents[0])
                fixture.write_bytes(contents[2])
                negative_exit, negative_error = run_checker([checker, fixture], 1, args.timeout, args.trusted_execution)
        except (LedgerError, OSError, UnicodeError, ValueError, RecursionError) as exc:
            positive_exit = negative_exit = None
            positive_error, negative_error = str(exc), ""
        ok = fingerprint is not None and fingerprint == check_fingerprint(check) and positive_exit == 0 and negative_exit == 1
        if not ok:
            failures += 1
        raw_reason = positive_error or negative_error
        reason = " ".join(raw_reason.split())
        suffix = f" reason={reason}" if reason else ""
        print(
            f"{'PASS' if ok else 'FAIL'} id={lesson_id} "
            f"positive={positive_exit} negative={negative_exit}{suffix}"
        )
        results.append((lesson_id, positive_exit, negative_exit, ok, fingerprint))

    if not args.dry_run:
        for lesson_id, positive_exit, negative_exit, ok, fingerprint in results:
            append_event(
                store,
                {
                    "v": SCHEMA_VERSION,
                    "kind": "proof",
                    "at": now_utc(),
                    "id": lesson_id,
                    "positive_exit": positive_exit,
                    "negative_exit": negative_exit,
                    "ok": ok,
                    "check_hash": fingerprint or "0" * 64,
                },
                False,
            )
    return EXIT_FAIL if failures else EXIT_OK


def cmd_preflight(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = fold(load_events(store))
    requested = [parse_scope(scope) for scope in args.scope] if args.scope else []
    tokens = keyword_tokens(args.text or "")
    phrase = " " + " ".join(re.findall(r"[\w-]+", (args.text or "").casefold())) + " "
    matched: list[tuple[str, dict[str, Any]]] = []
    for lesson_id, row in rows.items():
        lesson = row["lesson"]
        scope = lesson.get("scope") or {}
        scope_kind = scope.get("kind")
        scope_value = scope.get("value")
        if requested and scope_kind != "user" and (scope_kind, scope_value) not in requested:
            continue
        keywords = [str(item).casefold() for item in lesson.get("keywords") or []]
        if tokens and keywords and not any(" " + " ".join(re.findall(r"[\w-]+", item)) + " " in phrase for item in keywords):
            continue
        matched.append((lesson_id, row))

    matched.sort(
        key=lambda item: (
            STATUS_ORDER[item[1]["status"]],
            str(item[1]["lesson"].get("category", "")),
            item[0],
        )
    )
    limit = args.limit
    shown = matched if limit == 0 else matched[:limit]
    for lesson_id, row in shown:
        lesson = row["lesson"]
        scope = lesson.get("scope") or {}
        print(
            f"[{row['status'].upper()}] id={lesson_id[:12]} "
            f"category={lesson.get('category')} scope={scope.get('kind')}:{scope.get('value')} "
            f"repeats={row['repeats']} blocked={row['blocked_attempts']}"
        )
        print(f"  expected: {lesson.get('expected')}")
        if row["needs_review"]:
            print("  recurrence: revised control required before verification")
        check = row["check"]
        if check is None:
            print("  check: none")
        else:
            print(f"  check+: {check['positive']}")
            print(f"  check-: {check['negative']}")
    if limit and len(matched) > limit:
        print(f"... {len(matched) - limit} more matched; use --limit 0")
    unverified = [item for item in matched if item[1]["status"] != "verified"]
    if unverified and not args.allow_unverified:
        print(f"preflight: {len(unverified)} matched lesson(s) are not verified")
        return EXIT_FAIL
    return EXIT_OK


def cmd_stats(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = fold(load_events(store))
    by_status = Counter(row["status"] for row in rows.values())
    by_category = Counter(str(row["lesson"].get("category")) for row in rows.values())
    signature_counts: Counter[str] = Counter()
    for row in rows.values():
        signature = str(row["lesson"].get("signature", ""))
        signature_counts[signature] += 1 + row["repeats"]
    top = sorted(signature_counts.items(), key=lambda item: (-item[1], item[0]))[:10]
    payload: dict[str, Any] = {
        "lessons": len(rows),
        "by_status": {key: by_status[key] for key in sorted(by_status)},
        "by_category": {key: by_category[key] for key in sorted(by_category)},
        "repeat_events": sum(row["repeats"] for row in rows.values()),
        "review_required_ids": sorted(lid for lid, row in rows.items() if row["needs_review"]),
        "blocked_attempts": sum(row["blocked_attempts"] for row in rows.values()),
        "top_signatures": [{"signature": key, "count": value} for key, value in top],
        "open_ids": sorted(lesson_id for lesson_id, row in rows.items() if row["status"] == "open"),
    }
    if args.as_json:
        print(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    else:
        status_text = " ".join(f"{key}={payload['by_status'][key]}" for key in payload["by_status"])
        print(f"lessons={payload['lessons']} {status_text} repeats={payload['repeat_events']}")
        for key in payload["by_category"]:
            print(f"category {key}={payload['by_category'][key]}")
        for item in payload["top_signatures"]:
            print(f"signature {item['signature'][:12]} count={item['count']}")
    return EXIT_OK


def cmd_export(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = fold(load_events(store))
    selected = [
        (lesson_id, row)
        for lesson_id, row in rows.items()
        if row["status"] == "verified" or (args.include_open and row["status"] != "verified")
    ]
    selected.sort(key=lambda item: (str(item[1]["lesson"].get("category", "")), item[0]))
    if args.format == "json":
        exported: list[dict[str, Any]] = []
        for lesson_id, row in selected:
            lesson = row["lesson"]
            check = row["check"]
            exported.append({
                "id": lesson_id,
                "category": lesson.get("category"),
                "expected": lesson.get("expected"),
                "status": row["status"],
                "check": ({"positive": check["positive"], "negative": check["negative"]}
                          if check is not None else None),
            })
        print(canonical({"lessons": exported}))
        return EXIT_OK
    print("## lesson-gate rules")
    if not selected:
        print()
        print("No lessons exported.")
        return EXIT_OK
    for lesson_id, row in selected:
        lesson = row["lesson"]
        print(
            f"- [{lesson.get('category')}] {lesson.get('expected')} "
            f"(id {lesson_id[:12]}, {row['status']})"
        )
        check = row["check"]
        if check is not None:
            print(f"  - check+: {check['positive']}")
            print(f"  - check-: {check['negative']}")
    return EXIT_OK


def _run_bounded_threaded(
    process: subprocess.Popen[bytes], fd: int, output: Any, timeout: float
) -> tuple[int, bool]:
    """Fallback drain for platforms where selectors cannot poll a pipe fd
    (e.g. Windows): a reader thread spools stdout under the same byte cap.
    The child is always waited (and killed on deadline/overflow), never
    abandoned. After the leader exits, the reader gets only a short grace
    (0.5s, mirroring the selector loop's idle-after-exit break) to drain
    buffered tail bytes; a grandchild still holding the pipe must neither
    strand the run nor append its late output to the host's."""
    import threading

    overflow = False
    total = 0
    stop = threading.Event()

    def _drain() -> None:
        nonlocal overflow, total
        while not stop.is_set():
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return
            if not chunk or stop.is_set():
                return
            total += len(chunk)
            if total > _MAX_ARTIFACT_BYTES:
                overflow = True
                if process.poll() is None:
                    process.kill()
                return
            try:
                output.write(chunk)
            except (OSError, ValueError):
                return

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        reader.join(timeout=5)
        stop.set()
        if process.stdout is not None:
            process.stdout.close()
        raise subprocess.TimeoutExpired(process.args, timeout)
    reader.join(timeout=0.5)
    if reader.is_alive():
        # A descendant still holds the pipe. Stop accepting its bytes and
        # abandon the blocked daemon reader (it rechecks `stop` after its
        # current read returns and discards whatever arrives).
        stop.set()
        if process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass
    return (124 if overflow else code), overflow


def _run_bounded(command: list[str], output: Any, timeout: float) -> tuple[int, bool]:
    """Run a host command spooling stdout to ``output`` under a byte cap.

    Returns (exit_code, overflowed). Overflow maps to 124; a deadline
    expiry raises TimeoutExpired for the caller to report. The drain
    loop is single-threaded (selectors own the pipe), so a grandchild
    inheriting stdout can neither strand buffered tail bytes nor hold
    the run open after the host exits.
    """
    process = subprocess.Popen(command, shell=False, stdout=subprocess.PIPE)
    assert process.stdout is not None
    fd = process.stdout.fileno()
    overflow = False
    total = 0
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    try:
        selector.register(fd, selectors.EVENT_READ)
        selector.select(timeout=0)
    except (OSError, ValueError):
        selector.close()
        return _run_bounded_threaded(process, fd, output, timeout)
    idle_after_exit = 0
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                process.wait()
                raise subprocess.TimeoutExpired(command, timeout)
            events = selector.select(timeout=min(0.05, remaining))
            if events:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                idle_after_exit = 0
                total += len(chunk)
                if total > _MAX_ARTIFACT_BYTES:
                    overflow = True
                    process.kill()
                    break
                output.write(chunk)
                continue
            if process.poll() is not None:
                idle_after_exit += 1
                if idle_after_exit >= 10:
                    break
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait()
    code = process.wait()
    process.stdout.close()
    return (124 if overflow else code), overflow


def cmd_run(args: argparse.Namespace) -> int:
    scope_kind, scope_value = parse_scope(args.scope)
    if not normalize_text(args.label):
        raise LedgerError("run requires a nonempty, nonsecret label")
    command = args.argv[1:] if args.argv and args.argv[0] == "--" else args.argv
    if not command:
        raise LedgerError("run requires a command after --")
    # Validate the ledger before executing the explicitly supplied host command.
    store = resolve_store(args.store)
    if not (store / ".lock").exists():
        load_events(store)
    with ledger_lock(store):
        fold(load_events(store))
    timeout = getattr(args, "timeout", _MAX_TIMEOUT_SECONDS)
    if not _valid_timeout(timeout):
        raise LedgerError("invalid timeout")
    output = getattr(args, "output", None)
    try:
        if output is None:
            code = subprocess.run(command, shell=False, check=False,
                                  timeout=timeout).returncode
        else:
            code, overflow = _run_bounded(command, output, timeout)
            if overflow:
                print(f"run: output exceeds {_MAX_ARTIFACT_BYTES} bytes",
                      file=sys.stderr)
    except subprocess.TimeoutExpired:
        print(f"run: timed out after {timeout} seconds", file=sys.stderr)
        code = 124
    except OSError as exc:
        print(f"run: {exc}", file=sys.stderr)
        code = 127
    if code != 0:
        # Do not copy command arguments or output into the ledger: they may contain secrets.
        label = normalize_text(args.label)
        if not label:
            raise LedgerError("run requires a nonempty, nonsecret label")
        record = argparse.Namespace(
            scope=f"{scope_kind}:{scope_value}", trigger=args.trigger,
            category="other", expected=f"{label} exits 0",
            actual=f"{label} exits {code}", evidence=f"exit={code}",
            keywords="", store=args.store, dry_run=False)
        with ledger_lock(store):
            cmd_add(record)
    return code if code >= 0 else 128 - code


def cmd_recur(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = fold(load_events(store))
    if args.id not in rows:
        raise LedgerError(f"unknown lesson id: {args.id}")
    append_event(store, {"v": SCHEMA_VERSION, "kind": "repeat", "at": now_utc(),
                         "id": args.id}, args.dry_run)
    print(f"recurrence id={args.id} count={rows[args.id]['repeats'] + 1}; review required")
    return EXIT_OK


def verify_output(args: argparse.Namespace) -> int:
    store = resolve_store(args.store)
    rows = scoped_rows(fold(load_events(store)), args.scope)
    active = [(lid, row) for lid, row in sorted(rows.items())
              if row["check"] and row["check"].get("target") == "output"]
    if not active:
        return EXIT_OK
    if not args.artifact:
        print("delivery: output checks require --artifact or guard")
        return EXIT_FAIL
    path = Path(args.artifact)
    if not path.is_file():
        print("delivery: staged output is missing")
        return EXIT_FAIL
    try:
        with path.open("rb") as handle:
            payload = handle.read(_MAX_ARTIFACT_BYTES + 1)
    except OSError:
        print("delivery: staged output is missing")
        return EXIT_FAIL
    if len(payload) > _MAX_ARTIFACT_BYTES:
        print("delivery: staged output exceeds 16 MiB")
        return EXIT_FAIL
    failed = False
    for lid, row in active:
        if row["status"] != "verified":
            failed = True
            continue
        code: int | None = None
        reason = ""
        try:
            fingerprint, contents = check_material(row["check"])
            if fingerprint != row["proof"]["check_hash"]:
                raise LedgerError("checker changed after verification")
            with tempfile.TemporaryDirectory(prefix="lesson-gate-output-") as directory:
                checker, fixture = Path(directory) / "checker.py", Path(directory) / "fixture"
                checker.write_bytes(contents[0])
                fixture.write_bytes(payload)
                code, reason = run_checker([checker, fixture], 1, args.timeout, args.trusted_execution)
            if fingerprint != check_fingerprint(row["check"]):
                code = None
                reason = "checker changed after verification"
        except (LedgerError, OSError, UnicodeError, ValueError, RecursionError) as exc:
            code = None
            reason = str(exc)
        suffix = ""
        if code != 0 and reason:
            suffix = f" reason={' '.join(reason.split())[:500]}"
        print(f"output: {'PASS' if code == 0 else 'FAIL'} id={lid} exit={code}{suffix}")
        if code != 0:
            failed = True
            if code == 1:
                # The control worked: count the blocked attempt, permit corrected retry.
                append_event(store, {"v": SCHEMA_VERSION, "kind": "blocked", "at": now_utc(),
                                     "id": lid}, False)
    return EXIT_FAIL if failed else EXIT_OK


def cmd_gate(args: argparse.Namespace) -> int:
    # Both boundaries load all lessons in scope; keyword filters cannot hide debt.
    print(f"gate: {args.phase}", flush=True)
    verification = cmd_verify(argparse.Namespace(
        store=args.store, scope=args.scope, dry_run=False, timeout=args.timeout,
        trusted_execution=args.trusted_execution))
    preflight = cmd_preflight(argparse.Namespace(
        store=args.store, scope=args.scope, text="", limit=0, allow_unverified=False))
    output = EXIT_OK
    if verification == EXIT_OK and preflight == EXIT_OK and args.phase == "delivery":
        output = verify_output(args)
    if verification != EXIT_OK or preflight != EXIT_OK or output != EXIT_OK:
        print(f"gate: {args.phase} BLOCKED")
        return EXIT_FAIL
    print(f"gate: {args.phase} PASS")
    return EXIT_OK


def cmd_guard(args: argparse.Namespace) -> int:
    # Do not hold a lock over host work: a host may itself record corrections.
    store = resolve_store(args.store)
    if not normalize_text(args.label) or not (args.argv and args.argv != ["--"]):
        raise LedgerError("guard requires a label and a command")
    if not (store / ".lock").exists():
        load_events(store)
    scopes = [args.scope] + (args.also_scope or [])
    for scope in scopes:
        parse_scope(scope)
    def gate(phase: str, artifact: str | None = None) -> int:
        with ledger_lock(store):
            return cmd_gate(argparse.Namespace(store=args.store, scope=scopes, phase=phase,
                            timeout=args.timeout, trusted_execution=args.trusted_execution, artifact=artifact))
    start = gate("start")
    if start != EXIT_OK:
        return start
    # Hold stdout until delivery passes. Host side effects and stderr cannot be undone.
    with tempfile.TemporaryDirectory(prefix="lesson-gate-guard-") as directory:
        staged = Path(directory) / "output"
        snapshot = Path(directory) / "checked"
        with staged.open("wb") as output:
            args.output = output
            code = cmd_run(args)
        # Snapshot the staged bytes the delivery gate will check and
        # release exactly those: a daemon inheriting the staged stdout
        # must not alter released bytes after the check has passed.
        oversized = False
        with staged.open("rb") as source, snapshot.open("wb") as dest:
            total = 0
            while True:
                chunk = source.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_ARTIFACT_BYTES:
                    oversized = True
                    break
                dest.write(chunk)
        if oversized:
            print("guard: task stdout withheld", flush=True)
            return code if code != EXIT_OK else EXIT_FAIL
        end = gate("delivery", str(snapshot))
        if code != EXIT_OK or end != EXIT_OK:
            print("guard: task stdout withheld", flush=True)
            return code if code != EXIT_OK else end
        with snapshot.open("rb") as released:
            sys.stdout.flush()
            shutil.copyfileobj(released, sys.stdout.buffer)
            sys.stdout.buffer.flush()
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--store",
        default=None,
        help="ledger directory (default: ~/.qoder/lesson-gate)",
    )

    parser = argparse.ArgumentParser(prog="lesson-gate", description=__doc__)
    parser.add_argument("--version", action="version", version=f"lesson-gate {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", parents=[common], help="record a lesson or a repeat")
    add.add_argument("--scope", required=True, help="kind:value, e.g. user:global or repo:owner/name")
    add.add_argument("--trigger", required=True, choices=TRIGGERS)
    add.add_argument("--category", required=True, choices=CATEGORIES)
    add.add_argument("--expected", required=True)
    add.add_argument("--actual", required=True)
    add.add_argument("--evidence", default="")
    add.add_argument("--keywords", default="", help="comma-separated match tokens")
    add.add_argument("--dry-run", action="store_true")
    add.set_defaults(func=cmd_add)

    promote = sub.add_parser("promote", parents=[common], help="attach an executable check")
    promote.add_argument("id")
    promote.add_argument("--positive", required=True, help="command that must exit 0 on the fixed state")
    promote.add_argument("--negative", required=True, help="command that must exit non-zero on the bad state")
    promote.add_argument("--cwd", default=None)
    promote.add_argument("--target", choices=("fixture", "output"), default="fixture", help="output also checks staged task output at delivery")
    promote.add_argument("--dry-run", action="store_true")
    promote.set_defaults(func=cmd_promote)

    verify = sub.add_parser("verify", parents=[common], help="run every check fail-closed")
    verify.add_argument("--record", action="store_true", help="compatibility flag; verification always records proof")
    verify.add_argument("--trusted-execution", action="store_true", help="explicitly run trusted checkers without sandbox")
    verify.add_argument("--dry-run", action="store_true", help="print planned work, run nothing")
    verify.add_argument("--timeout", type=_timeout_arg, default=120)
    verify.add_argument("--scope", action="append", help="repeat for applicable scopes; omit for all")
    verify.set_defaults(func=cmd_verify)

    preflight = sub.add_parser("preflight", parents=[common], help="load applicable rules")
    preflight.add_argument("--text", default="")
    preflight.add_argument("--scope", action="append", default=None, help="repeat for multiple scopes; omit for all")
    preflight.add_argument("--limit", type=int, default=20)
    preflight.add_argument("--allow-unverified", action="store_true")
    preflight.set_defaults(func=cmd_preflight)

    stats = sub.add_parser("stats", parents=[common], help="show counts and recurrence")
    stats.add_argument("--json", dest="as_json", action="store_true")
    stats.set_defaults(func=cmd_stats)

    export = sub.add_parser("export", parents=[common], help="print verified rules")
    export.add_argument("--format", choices=("agents", "json"), default="agents")
    export.add_argument("--include-open", action="store_true")
    export.set_defaults(func=cmd_export)

    run = sub.add_parser("run", parents=[common], help="execute an explicit host command and record nonzero exit")
    run.add_argument("--scope", required=True)
    run.add_argument("--label", required=True, help="nonsecret stable label for the command")
    run.add_argument("--trigger", choices=("command_failure","ci_failure"), default="command_failure")
    run.add_argument("--timeout", type=_timeout_arg, default=_MAX_TIMEOUT_SECONDS,
                     help=f"host command timeout in seconds (default { _MAX_TIMEOUT_SECONDS})")
    run.add_argument("argv", nargs=argparse.REMAINDER)
    run.set_defaults(func=cmd_run)

    recur = sub.add_parser("recur", parents=[common], help="record a recurrence by lesson ID and invalidate proof")
    recur.add_argument("id")
    recur.add_argument("--dry-run", action="store_true")
    recur.set_defaults(func=cmd_recur)

    gate = sub.add_parser("gate", parents=[common], help="fresh verification and strict preflight at a task boundary")
    gate.add_argument("--phase", required=True, choices=("start", "delivery"))
    gate.add_argument("--scope", action="append", help="repeat for applicable scopes; omit for all")
    gate.add_argument("--timeout", type=_timeout_arg, default=120)
    gate.add_argument("--artifact", help="staged output file for delivery-time output checks")
    gate.add_argument("--trusted-execution", action="store_true")
    gate.set_defaults(func=cmd_gate)

    guard = sub.add_parser("guard", parents=[common], help="run a host task only between passing gates")
    guard.add_argument("--scope", required=True)
    guard.add_argument("--also-scope", action="append")
    guard.add_argument("--label", required=True)
    guard.add_argument("--trigger", choices=("command_failure", "ci_failure"), default="command_failure")
    guard.add_argument("--timeout", type=_timeout_arg, default=120)
    guard.add_argument("--trusted-execution", action="store_true")
    guard.add_argument("argv", nargs=argparse.REMAINDER)
    guard.set_defaults(func=cmd_guard)

    return parser


def _configure_console() -> None:
    # Localized OS error text (e.g. WinError strings) must not break UTF-8
    # consumers of our output; pin console streams to UTF-8 when possible.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if "timeout" in vars(args) and not _valid_timeout(args.timeout):
            raise LedgerError("invalid timeout or limit")
        if getattr(args, "limit", 0) < 0:
            raise LedgerError("invalid timeout or limit")
        store = resolve_store(args.store)
        if args.command not in {"run", "guard"} and not getattr(args, "dry_run", False) and (args.command in {"add", "promote", "verify", "recur", "gate"} or (store / ".lock").exists()):
            if not (store / ".lock").exists():
                load_events(store)
            with ledger_lock(store):
                result: int = args.func(args)
                return result
        result = args.func(args)
        return result
    except LedgerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except (OSError, UnicodeError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
