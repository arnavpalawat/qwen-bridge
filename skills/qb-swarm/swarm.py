#!/usr/bin/env python3
"""Run one wave of qb tasks in parallel and report each run's outcome.

    python3 swarm.py TASKS.jsonl [--jobs 4] [--stagger 3] [--out DIR]

Run it from inside the target repo; paths in tasks are relative to the cwd.
Each JSONL line is one task:

    {"task": "add slugify(s) to textkit/text.py", "files": ["textkit/text.py"],
     "read": ["textkit/util.py"], "verify": "pytest -q tests/test_text.py"}

Only "task" is required. qb is invoked with an argv list (no shell).

Why the limits:
  --jobs 4     the Modal endpoint serves 4 requests at once (modal_app.py); more just queue.
  --stagger 3  qb's worktree creation takes no lock, so starts are spaced apart, and a run
               that still hits a git lock error is retried.

Outputs: DIR/NN.log per task (qb stdout + stderr) and DIR/results.json. Exit code 0 when
every task ran clean, 2 otherwise. Never accepts, drops or commits anything.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

QB = os.environ.get("QB_BIN", "qb")
LOCK_RETRIES = 2
LOCK_RE = re.compile(r"\.lock\b|could not lock|unable to create .*lock", re.I)
BRANCH_RE = re.compile(r"^qwen/(\S+)$", re.M)
NOCHANGE_RE = re.compile(r"^run (\S+): no changes", re.M)
PRINT_LOCK = threading.Lock()


def load_tasks(path: Path) -> list[dict]:
    tasks = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        t = json.loads(line)
        if not isinstance(t, dict) or not isinstance(t.get("task"), str) or not t["task"].strip():
            raise ValueError(f"{path}:{n}: each line needs a non-empty \"task\" string")
        for key in ("files", "read"):
            if not isinstance(t.get(key, []), list) or not all(isinstance(p, str) for p in t.get(key, [])):
                raise ValueError(f"{path}:{n}: \"{key}\" must be a list of paths")
        if t.get("verify") is not None and not isinstance(t["verify"], str):
            raise ValueError(f"{path}:{n}: \"verify\" must be a string")
        tasks.append(t)
    return tasks


def build_argv(t: dict) -> list[str]:
    argv = [QB, "run", t["task"]]  # "run" keeps a task like "diff …" from being read as a subcommand
    for p in t.get("files", []):
        argv += ["-f", p]
    for p in t.get("read", []):
        argv += ["-r", p]
    if t.get("verify"):
        argv += ["--verify", t["verify"]]
    return argv


def classify(code: int, stdout: str) -> tuple[str, str | None]:
    """(status, run_id). status: ok | needs-review | no-change | error."""
    m = BRANCH_RE.search(stdout)
    if m:
        return ("ok" if code == 0 else "needs-review"), m.group(1)
    m = NOCHANGE_RE.search(stdout)
    if m:
        return "no-change", m.group(1)
    return "error", None


class Starter:
    """Spaces process starts at least `gap` seconds apart across threads."""

    def __init__(self, gap: float):
        self.gap, self.lock, self.last = gap, threading.Lock(), float("-inf")

    def wait(self) -> None:
        with self.lock:
            delay = self.last + self.gap - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self.last = time.monotonic()


def run_one(i: int, t: dict, starter: Starter, out: Path) -> dict:
    argv = build_argv(t)
    attempts = 0
    while True:
        attempts += 1
        starter.wait()
        t0 = time.monotonic()
        p = subprocess.run(argv, capture_output=True, text=True)
        # qb exits 1 on setup errors such as git lock contention; those never created a run.
        if p.returncode == 1 and attempts <= LOCK_RETRIES and LOCK_RE.search(p.stderr):
            continue
        break
    status, run_id = classify(p.returncode, p.stdout)
    log = out / f"{i:02d}.log"
    log.write_text(f"$ {' '.join(argv)}\n\n{p.stdout}\n--- stderr ---\n{p.stderr}")
    err_lines = p.stderr.strip().splitlines()
    summary = p.stdout.strip() or (err_lines[-1] if err_lines else "")
    res ={"n": i, "task": t["task"], "status": status, "run_id": run_id, "exit": p.returncode,
           "attempts": attempts, "seconds": round(time.monotonic() - t0, 1), "log": str(log), "summary": summary}
    with PRINT_LOCK:
        print(f"[{i:02d}] {status:<12} {run_id or '-':<22} {t['task'].splitlines()[0][:60]}", flush=True)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tasks", type=Path)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--stagger", type=float, default=3.0)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)

    if shutil.which(QB) is None:
        print(f"swarm: {QB} not found on PATH", file=sys.stderr)
        return 1
    try:
        tasks = load_tasks(a.tasks)
    except (OSError, ValueError) as e:
        print(f"swarm: {e}", file=sys.stderr)
        return 1
    if not tasks:
        print("swarm: no tasks", file=sys.stderr)
        return 1
    out = a.out or a.tasks.with_suffix(".out")
    out.mkdir(parents=True, exist_ok=True)

    print(f"swarm: {len(tasks)} task(s), {a.jobs} at a time → {out}", flush=True)
    starter = Starter(a.stagger)
    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as pool:
        results = list(pool.map(lambda it: run_one(it[0], it[1], starter, out), enumerate(tasks, 1)))

    (out / "results.json").write_text(json.dumps(results, indent=2))
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("swarm: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) + f" · {out / 'results.json'}")
    return 0 if counts.get("ok", 0) == len(results) else 2


if __name__ == "__main__":
    sys.exit(main())
