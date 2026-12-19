"""Run the user's verification command in the run's worktree. No shell."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

TAIL_LINES = 80


def run_verify(cmd: str, cwd: Path, timeout: int = 600) -> tuple[bool, str]:
    try:
        argv = shlex.split(cmd)
    except ValueError as e:
        return False, f"could not parse verify command: {e}"
    if not argv:
        return False, "empty verify command"
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except FileNotFoundError:
        return False, f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    output = (p.stdout or "") + (p.stderr or "")
    tail = "\n".join(output.rstrip().splitlines()[-TAIL_LINES:])
    return p.returncode == 0, tail
