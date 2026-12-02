#!/usr/bin/env node
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const script = path.join(__dirname, "lesson_gate.py");
const probe = "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)";

function candidates() {
  const found = [];
  if (process.env.LESSON_GATE_PYTHON) {
    found.push([process.env.LESSON_GATE_PYTHON]);
  }
  if (process.platform === "win32") {
    found.push(["py", "-3"]);
    const local = process.env.LOCALAPPDATA;
    if (local) {
      const base = path.join(local, "Programs", "Python");
      try {
        const names = fs
          .readdirSync(base)
          .filter((name) => /^Python3\d+$/.test(name))
          .sort()
          .reverse();
        for (const name of names) {
          found.push([path.join(base, name, "python.exe")]);
        }
      } catch {
        // no per-user Python install
      }
    }
  }
  found.push(["python3"], ["python"]);
  return found;
}

for (const [exe, ...prefix] of candidates()) {
  const check = spawnSync(exe, [...prefix, "-c", probe], { stdio: "ignore" });
  if (check.error || check.status !== 0) {
    continue;
  }
  const result = spawnSync(exe, [...prefix, script, ...process.argv.slice(2)], {
    stdio: "inherit",
  });
  if (result.error) {
    continue;
  }
  process.exit(result.status === null ? 2 : result.status);
}

console.error("lesson-gate: no Python 3.11+ interpreter found; set LESSON_GATE_PYTHON");
process.exit(2);
