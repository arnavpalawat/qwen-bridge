"""skills/qb-swarm/swarm.py against a fake qb executable."""

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

SWARM = Path(__file__).resolve().parents[1] / "skills" / "qb-swarm" / "swarm.py"

# Fake qb: records argv and start time; behaviour is chosen by a keyword in the task text.
FAKE_QB = r'''#!{python}
import json, os, sys, time
log = os.environ["FAKE_QB_LOG"]
task = sys.argv[2]
with open(log, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "t": time.monotonic()}}) + "\n")
if "LOCKONCE" in task:
    marker = log + ".locked"
    if not os.path.exists(marker):
        open(marker, "w").close()
        print("qb: git worktree add failed: fatal: Unable to create '.git/index.lock': File exists.", file=sys.stderr)
        sys.exit(1)
time.sleep(0.2)
if "NOCHANGE" in task:
    print("run 20260101-000000-aaaa: no changes (cleaned up)"); sys.exit(2)
if "BOOM" in task:
    print("qb: ConnectionError: refused", file=sys.stderr); sys.exit(1)
if "VFAIL" in task:
    print("qwen/20260101-000000-cccc\n  a.py  +1/-0\n  verify: fail"); sys.exit(2)
print("qwen/20260101-000000-bbbb\n  a.py  +1/-0\n  verify: pass"); sys.exit(0)
'''


@pytest.fixture
def swarm(tmp_path, monkeypatch):
    qb = tmp_path / "qb"
    qb.write_text(FAKE_QB.format(python=sys.executable))
    qb.chmod(qb.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("QB_BIN", str(qb))
    monkeypatch.setenv("FAKE_QB_LOG", str(log))
    spec = importlib.util.spec_from_file_location("swarm", SWARM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, log


def write_tasks(path: Path, tasks) -> Path:
    path.write_text("".join(json.dumps(t) + "\n" for t in tasks))
    return path


def test_argv_has_no_shell_and_forces_run_subcommand(swarm):
    mod, _ = swarm
    argv = mod.build_argv({"task": "diff things; rm -rf /", "files": ["a.py", "b c.py"], "read": ["r.py"],
                           "verify": "pytest -q"})
    assert argv[1:] == ["run", "diff things; rm -rf /", "-f", "a.py", "-f", "b c.py", "-r", "r.py",
                        "--verify", "pytest -q"]


@pytest.mark.parametrize("line", ['{"files": ["a.py"]}', '{"task": "  "}', '{"task": "x", "files": "a.py"}',
                                  '{"task": "x", "verify": 1}', '["x"]'])
def test_rejects_malformed_tasks(swarm, tmp_path, line):
    mod, _ = swarm
    (tmp_path / "t.jsonl").write_text(line + "\n")
    with pytest.raises(ValueError):
        mod.load_tasks(tmp_path / "t.jsonl")


def test_wave_statuses_results_and_exit_code(swarm, tmp_path):
    mod, log = swarm
    tasks = write_tasks(tmp_path / "wave.jsonl", [
        {"task": "fine", "files": ["a.py"]},
        {"task": "VFAIL please"},
        {"task": "NOCHANGE please"},
        {"task": "BOOM please"},
        {"task": "LOCKONCE please"},
    ])
    code = mod.main([str(tasks), "--jobs", "3", "--stagger", "0.05"])
    assert code == 2
    results = json.loads((tmp_path / "wave.out" / "results.json").read_text())
    by_task = {r["task"].split()[0]: r for r in results}
    assert [r["n"] for r in results] == [1, 2, 3, 4, 5]
    assert by_task["fine"]["status"] == "ok" and by_task["fine"]["run_id"] == "20260101-000000-bbbb"
    assert by_task["VFAIL"]["status"] == "needs-review" and by_task["VFAIL"]["run_id"] == "20260101-000000-cccc"
    assert by_task["NOCHANGE"]["status"] == "no-change"
    assert by_task["BOOM"]["status"] == "error" and "ConnectionError" in by_task["BOOM"]["summary"]
    assert by_task["LOCKONCE"]["status"] == "ok" and by_task["LOCKONCE"]["attempts"] == 2
    assert all(Path(r["log"]).is_file() for r in results)
    assert len(log.read_text().splitlines()) == 6  # 5 tasks + 1 lock retry


def test_concurrency_cap_and_stagger(swarm, tmp_path, monkeypatch):
    mod, _ = swarm
    real_run, lock = mod.subprocess.run, __import__("threading").Lock()
    starts, active, peak = [], [0], [0]

    def tracked(*a, **kw):  # measured in the runner, not in the child, so interpreter startup doesn't skew it
        with lock:
            starts.append(mod.time.monotonic())
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        try:
            return real_run(*a, **kw)
        finally:
            with lock:
                active[0] -= 1

    monkeypatch.setattr(mod.subprocess, "run", tracked)
    tasks = write_tasks(tmp_path / "w.jsonl", [{"task": f"fine {i}"} for i in range(6)])
    assert mod.main([str(tasks), "--jobs", "2", "--stagger", "0.1"]) == 0
    starts.sort()
    assert min(b - a for a, b in zip(starts, starts[1:])) >= 0.099
    assert peak[0] == 2


def test_missing_qb_binary(swarm, tmp_path, monkeypatch):
    mod, _ = swarm
    monkeypatch.setattr(mod, "QB", str(tmp_path / "nope"))
    tasks = write_tasks(tmp_path / "w.jsonl", [{"task": "x"}])
    assert mod.main([str(tasks)]) == 1
