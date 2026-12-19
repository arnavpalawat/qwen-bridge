import subprocess
from pathlib import Path

import pytest

from bridge import workspace as ws


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    sh(r, "git", "init", "-q", "-b", "main")
    sh(r, "git", "config", "user.email", "t@t")
    sh(r, "git", "config", "user.name", "t")
    (r / ".gitignore").write_text(".venv/\n.env\n")
    (r / "a.py").write_text("x = 1\n")
    sh(r, "git", "add", "-A")
    sh(r, "git", "commit", "-q", "-m", "init")
    # dirty state: modified tracked, staged new file, untracked file, ignored secret + venv
    (r / "a.py").write_text("x = 1\ny = 2\n")
    (r / "staged.py").write_text("s = 1\n")
    sh(r, "git", "add", "staged.py")
    (r / "untracked.py").write_text("u = 1\n")
    (r / ".env").write_text("SECRET=1\n")
    (r / ".venv").mkdir()
    return r


def status(r):
    return sh(r, "git", "status", "--porcelain")


def test_snapshot_includes_dirty_and_untracked_without_touching_tree(repo):
    before = status(repo)
    run = ws.create(repo, "task")
    assert status(repo) == before  # user's tree/index untouched
    assert (run.wt / "a.py").read_text() == "x = 1\ny = 2\n"
    assert (run.wt / "staged.py").exists() and (run.wt / "untracked.py").exists()
    assert (run.wt / ".venv").is_symlink() and (run.wt / ".env").is_symlink()
    assert ".qwen-bridge" not in status(repo)  # excluded


def test_commit_diff_accept_roundtrip(repo):
    run = ws.create(repo, "task")
    (run.wt / "a.py").write_text("x = 1\ny = 2\nz = 3\n")
    (run.wt / "new.py").write_text("n = 1\n")
    assert ws.commit(run, "qwen edits", ["a.py", "new.py"])
    d = ws.diff(run)
    assert "+z = 3" in d and "new.py" in d
    assert ".venv" not in d and ".env" not in d and "untracked.py" not in d
    mode = ws.accept(run)
    assert mode == "applied"
    assert (repo / "a.py").read_text() == "x = 1\ny = 2\nz = 3\n"
    assert (repo / "new.py").exists()
    assert not run.wt.exists()
    assert "qwen/" not in sh(repo, "git", "branch")
    assert ws.load(repo, run.run_id).status == "accepted"


def test_accept_conflict_reported_not_forced(repo):
    run = ws.create(repo, "task")
    (run.wt / "a.py").write_text("x = 100\ny = 2\n")
    ws.commit(run, "qwen edits", ["a.py"])
    (repo / "a.py").write_text("x = 999\ny = 2\n")  # user changed the same line meanwhile
    with pytest.raises(ws.WorkspaceError):
        ws.accept(run)
    assert "x = 999" in (repo / "a.py").read_text()


def test_drop_cleans_up(repo):
    run = ws.create(repo, "task")
    ws.drop(run)
    assert not run.wt.exists()
    assert "qwen/" not in sh(repo, "git", "branch")
    assert ws.load(repo, run.run_id[:12]).status == "dropped"  # prefix lookup


def test_no_change_commit_returns_false(repo):
    run = ws.create(repo, "task")
    assert ws.commit(run, "nothing", []) is False
    (run.wt / "junk.pyc").write_text("x")  # side effect, not Qwen-written
    assert ws.commit(run, "nothing", []) is False


def test_rejects_inside_worktree_and_empty_repo(repo, tmp_path):
    run = ws.create(repo, "task")
    with pytest.raises(ws.WorkspaceError):
        ws.create(run.wt, "nested")
    empty = tmp_path / "empty"
    empty.mkdir()
    sh(empty, "git", "init", "-q")
    with pytest.raises(ws.WorkspaceError):
        ws.create(empty, "x")
