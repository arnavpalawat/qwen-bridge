"""qb: terminal front-end.

    qb "task" [-f FILE ...] [-r FILE ...] [--verify "pytest -q"] [--debug]
    qb diff [ID] [--stat]    qb accept [ID]    qb drop [ID]
    qb list                  qb warm

ID defaults to the most recent run awaiting review; unique prefixes work.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import workspace as ws

SUBCOMMANDS = {"diff", "accept", "drop", "list", "warm"}


def _err(msg: str) -> int:
    print(f"qb: {msg}", file=sys.stderr)
    return 1


def _pick(root: Path, run_id: str | None) -> ws.Run:
    if run_id:
        return ws.load(root, run_id)
    pending = [r for r in ws.list_runs(root) if r.status == "committed"]
    if not pending:
        raise ws.WorkspaceError("no runs awaiting review")
    return pending[-1]


def cmd_run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="qb", description="Send a coding task to Qwen on Modal; edits land on a qwen/<id> branch.")
    ap.add_argument("task", help="what to change (quote it)")
    ap.add_argument("-f", "--file", action="append", default=[], help="editable file (repeatable); omit to let Qwen choose")
    ap.add_argument("-r", "--read", action="append", default=[], help="read-only context file (repeatable)")
    ap.add_argument("--verify", help='command to check the result in the worktree, e.g. "pytest -q"')
    ap.add_argument("--debug", action="store_true", help="log outgoing prompts to .qwen-bridge/runs/<id>.payload.jsonl")
    a = ap.parse_args(argv)

    from .client import QwenClient
    from .core import run, summary

    client = QwenClient()
    res = run(a.task, client, Path.cwd(), paths=a.file or None, read_only=a.read, verify_cmd=a.verify,
              log=lambda s: print(f"· {s}", file=sys.stderr), debug=a.debug)
    print(summary(res, client.usage))
    return 0 if res.changed and not res.failures and res.verify != "fail" else 2


def cmd_sub(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="qb")
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("diff", "accept", "drop"):
        p = sp.add_parser(name)
        p.add_argument("id", nargs="?")
        if name == "diff":
            p.add_argument("--stat", action="store_true")
    sp.add_parser("list")
    sp.add_parser("warm")
    a = ap.parse_args(argv)

    if a.cmd == "warm":
        from .client import QwenClient
        print("models:", ", ".join(QwenClient().warm()))
        return 0

    root = ws.repo_root(Path.cwd())
    if a.cmd == "list":
        for r in ws.list_runs(root):
            print(f"{r.run_id}  {r.status:<9}  {r.task.splitlines()[0][:70]}")
        return 0
    run_ = _pick(root, a.id)
    if a.cmd == "diff":
        sys.stdout.write(ws.diff(run_, stat=a.stat))
    elif a.cmd == "accept":
        print(f"{run_.run_id}: {ws.accept(run_)}")
    elif a.cmd == "drop":
        ws.drop(run_)
        print(f"{run_.run_id}: dropped")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] in SUBCOMMANDS:
            return cmd_sub(argv)
        if argv and argv[0] == "run":
            argv = argv[1:]
        return cmd_run(argv)
    except ws.WorkspaceError as e:
        return _err(str(e))
    except KeyboardInterrupt:
        return _err("interrupted (run cleaned up)")
    except Exception as e:  # network/config errors: one line, no traceback
        from .client import ConfigError
        if isinstance(e, ConfigError):
            return _err(str(e))
        return _err(f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    sys.exit(main())
