"""Local git isolation for each run.

Layout (inside the user's repo, excluded via .git/info/exclude):
    .qwen-bridge/wt/<run_id>/      git worktree on branch qwen/<run_id>
    .qwen-bridge/runs/<run_id>.json run metadata

Branch history:  HEAD ── snapshot (your dirty + untracked files) ── qwen edits
`base` = snapshot commit, so `git diff base qwen/<id>` is exactly Qwen's change.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .guard import is_denied

STATE_DIR = ".qwen-bridge"
SYMLINK_IF_IGNORED = (".venv", "venv", "node_modules", ".env", ".env.local", ".env.test", ".env.development")
GIT_ID = ["-c", "user.name=qwen-bridge", "-c", "user.email=qwen-bridge@localhost", "-c", "commit.gpgsign=false"]


class WorkspaceError(RuntimeError):
    pass


def git(cwd: Path, *args: str, check: bool = True, input: bytes | None = None) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, input=input)
    if check and p.returncode != 0:
        raise WorkspaceError(f"git {' '.join(args)} failed: {p.stderr.decode(errors='replace').strip()}")
    return p


def out(cwd: Path, *args: str) -> str:
    return git(cwd, *args).stdout.decode().strip()


def repo_root(start: Path) -> Path:
    p = git(start, "rev-parse", "--show-toplevel", check=False)
    if p.returncode != 0:
        raise WorkspaceError("not inside a git repository")
    root = Path(p.stdout.decode().strip())
    if f"/{STATE_DIR}/wt/" in root.as_posix() + "/":
        raise WorkspaceError("run qb from your repo, not from inside a qwen-bridge worktree")
    if git(root, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode != 0:
        raise WorkspaceError("repository has no commits yet; make an initial commit first")
    return root


@dataclass
class Run:
    run_id: str
    root: str
    worktree: str
    branch: str
    head: str        # user's HEAD at start
    base: str        # snapshot commit (Qwen's starting point)
    task: str
    created: float
    status: str = "open"   # open | committed | accepted | dropped | failed
    final: str = ""        # Qwen commit sha

    @property
    def wt(self) -> Path:
        return Path(self.worktree)


def _meta_path(root: Path, run_id: str) -> Path:
    return root / STATE_DIR / "runs" / f"{run_id}.json"


def save(run: Run) -> None:
    p = _meta_path(Path(run.root), run.run_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(run), indent=2))
    os.replace(tmp, p)


def load(root: Path, run_id: str) -> Run:
    p = _meta_path(root, run_id)
    if not p.is_file():
        # allow unique prefix
        matches = sorted((root / STATE_DIR / "runs").glob(f"{run_id}*.json")) if (root / STATE_DIR / "runs").is_dir() else []
        if len(matches) != 1:
            raise WorkspaceError(f"unknown run id: {run_id}")
        p = matches[0]
    return Run(**json.loads(p.read_text()))


def list_runs(root: Path) -> list[Run]:
    d = root / STATE_DIR / "runs"
    if not d.is_dir():
        return []
    return sorted((Run(**json.loads(p.read_text())) for p in d.glob("*.json")), key=lambda r: r.created)


def _ensure_excluded(root: Path) -> None:
    exclude = Path(out(root, "rev-parse", "--git-path", "info/exclude"))
    if not exclude.is_absolute():
        exclude = root / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    if f"/{STATE_DIR}/" not in existing.split("\n"):
        exclude.write_text(existing + ("" if existing.endswith("\n") or not existing else "\n") + f"/{STATE_DIR}/\n")


def _untracked(root: Path) -> list[str]:
    raw = git(root, "ls-files", "-z", "--others", "--exclude-standard").stdout.decode("utf-8", "replace")
    return [p for p in raw.split("\0") if p and not p.startswith(STATE_DIR + "/")]


def create(start: Path, task: str) -> Run:
    root = repo_root(start)
    _ensure_excluded(root)
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    branch = f"qwen/{run_id}"
    wt = root / STATE_DIR / "wt" / run_id
    head = out(root, "rev-parse", "HEAD")

    # Tracked dirty state (staged + unstaged) as a commit, without touching the user's tree.
    stash = out(root, "stash", "create")
    start_commit = out(root, *GIT_ID, "commit-tree", f"{stash}^{{tree}}", "-p", head, "-m", "qb: snapshot") if stash else head
    git(root, "worktree", "add", "-q", "-b", branch, str(wt), start_commit)

    # Untracked, non-ignored files (minus secrets) join the snapshot.
    copied = False
    for rel in _untracked(root):
        if is_denied(rel):
            continue
        src, dst = root / rel, wt / rel
        if src.is_file() and not src.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied = True
    if copied:
        git(wt, "add", "-A")
        git(wt, *GIT_ID, "commit", "-q", "--no-verify", "-m", "qb: snapshot untracked")
    base = out(wt, "rev-parse", "HEAD")

    # Ignored local state the tests may need (venvs, deps, env files): symlink, never committed.
    for name in SYMLINK_IF_IGNORED:
        src = root / name
        if src.exists() and not (wt / name).exists():
            ignored = any(git(root, "check-ignore", "-q", n, check=False).returncode == 0 for n in (name, name + "/"))
            if ignored:
                os.symlink(src, wt / name)

    run = Run(run_id, str(root), str(wt), branch, head, base, task, time.time())
    save(run)
    return run


def commit(run: Run, message: str) -> bool:
    """Commit everything Qwen changed in the worktree. Returns False if nothing changed."""
    git(run.wt, "add", "-A")
    # Never commit the convenience symlinks, even if .gitignore only matches them as directories.
    links = [n for n in SYMLINK_IF_IGNORED if (run.wt / n).is_symlink()]
    if links:
        git(run.wt, "reset", "-q", "--", *links, check=False)
    if git(run.wt, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    git(run.wt, *GIT_ID, "commit", "-q", "--no-verify", "-m", message)
    run.final = out(run.wt, "rev-parse", "HEAD")
    run.status = "committed"
    save(run)
    return True


def diff(run: Run, stat: bool = False) -> str:
    tip = run.final or run.branch
    args = ["diff", "--stat" if stat else "--patch", run.base, tip]
    return git(Path(run.root), *args).stdout.decode("utf-8", "replace")


def accept(run: Run) -> str:
    """Apply Qwen's diff onto the user's current working tree."""
    if run.status not in ("committed",):
        raise WorkspaceError(f"run {run.run_id} is {run.status}; nothing to accept")
    root = Path(run.root)
    patch = git(root, "diff", "--binary", run.base, run.final).stdout
    if not patch.strip():
        raise WorkspaceError("empty diff")
    if git(root, "apply", "--check", input=patch, check=False).returncode == 0:
        git(root, "apply", input=patch)
        mode = "applied"
    else:
        p = git(root, "apply", "--3way", input=patch, check=False)
        if p.returncode != 0:
            msg = p.stderr.decode(errors="replace").strip()
            raise WorkspaceError(f"patch did not apply cleanly (resolve conflicts, or `qb drop`):\n{msg}")
        mode = "applied with 3-way merge (changes are staged)"
    run.status = "accepted"
    save(run)
    _cleanup(run)
    return mode


def _cleanup(run: Run) -> None:
    root = Path(run.root)
    if run.wt.exists():
        git(root, "worktree", "remove", "--force", str(run.wt), check=False)
    git(root, "worktree", "prune", check=False)
    git(root, "branch", "-D", run.branch, check=False)


def drop(run: Run) -> None:
    _cleanup(run)
    run.status = "dropped"
    save(run)
