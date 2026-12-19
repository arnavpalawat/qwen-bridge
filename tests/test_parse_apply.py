import os
from pathlib import Path

import pytest

from bridge.apply import apply_edits
from bridge.guard import PathRejected, is_denied, safe_path
from bridge.parse import parse

BLOCK = """Added a helper.
```python
{path}
<<<<<<< SEARCH
{search}
=======
{replace}
>>>>>>> REPLACE
```
"""


def blk(path, search, replace):
    return BLOCK.format(path=path, search=search, replace=replace)


# ---------- parse ----------

def test_parse_basic_and_note():
    r = parse(blk("src/a.py", "x = 1", "x = 2"))
    assert not r.errors
    assert [(e.path, e.search, e.replace) for e in r.edits] == [("src/a.py", "x = 1", "x = 2")]
    assert r.note == "Added a helper."


def test_parse_multiple_blocks_and_decorated_path():
    text = blk("`a.py`", "", "print(1)") + blk("# b.py", "y", "z")
    r = parse(text)
    assert [e.path for e in r.edits] == ["a.py", "b.py"]
    assert r.edits[0].search == ""


def test_parse_malformed_reported():
    r = parse("a.py\n<<<<<<< SEARCH\nx\n>>>>>>> REPLACE\n")
    assert not r.edits and "divider" in r.errors[0]
    r = parse("a.py\n<<<<<<< SEARCH\nx\n=======\ny\n")
    assert not r.edits and "REPLACE" in r.errors[0]
    r = parse("<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n")
    assert not r.edits and "path" in r.errors[0]


# ---------- guard ----------

@pytest.mark.parametrize("rel", ["../x", "/etc/passwd", "~/x", "a/../../x", ".env", "conf/.env.prod",
                                 "keys/server.pem", ".git/config", "aws_secret.txt", ".qwen-bridge/x"])
def test_guard_rejects(tmp_path, rel):
    with pytest.raises(PathRejected):
        safe_path(tmp_path, rel)


def test_guard_allows_normal_and_keyboard(tmp_path):
    assert safe_path(tmp_path, "src/keyboard.py") == (tmp_path / "src/keyboard.py").resolve()
    assert not is_denied("monkey.py")


def test_guard_symlink_escape(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    os.symlink(outside, repo / "link")
    with pytest.raises(PathRejected):
        safe_path(repo, "link/f.py")


def test_guard_symlink_to_denied_inside(tmp_path):
    (tmp_path / ".env").write_text("SECRET=1")
    os.symlink(tmp_path / ".env", tmp_path / "config.txt")
    with pytest.raises(PathRejected):
        safe_path(tmp_path, "config.txt")


# ---------- apply ----------

def run(root: Path, text: str):
    return apply_edits(root, parse(text).edits)


def test_apply_exact(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("def f():\n    return 1\n")
    r = run(tmp_path, blk("a.py", "    return 1", "    return 2"))
    assert not r.failures
    assert f.read_text() == "def f():\n    return 2\n"
    assert (r.files["a.py"].added, r.files["a.py"].removed) == (1, 1)


def test_apply_create_new_file(tmp_path):
    r = run(tmp_path, blk("pkg/new.py", "", "X = 1"))
    assert not r.failures and r.files["pkg/new.py"].created
    assert (tmp_path / "pkg/new.py").read_text() == "X = 1\n"


def test_apply_whitespace_tolerant_reindents(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("class A:\n    def f(self):\n        return 1\n")
    # model dropped one indentation level
    r = run(tmp_path, blk("a.py", "def f(self):\n    return 1", "def f(self):\n    return 2"))
    assert not r.failures
    assert f.read_text() == "class A:\n    def f(self):\n        return 2\n"


def test_apply_ambiguous_and_missing(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x\nx\n")
    r = run(tmp_path, blk("a.txt", "x", "y") + blk("a.txt", "nope", "y"))
    reasons = [fl.reason for fl in r.failures]
    assert "2 places" in reasons[0] and "not found" in reasons[1]
    assert f.read_text() == "x\nx\n"


def test_apply_syntax_gate_blocks_write(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    r = run(tmp_path, blk("a.py", "x = 1", "x = (1"))
    assert r.failures and "syntax" in r.failures[0].reason
    assert f.read_text() == "x = 1\n"


def test_apply_rejects_traversal_and_edit_missing_file(tmp_path):
    r = run(tmp_path, blk("../evil.py", "", "x") + blk("missing.py", "a", "b"))
    assert len(r.failures) == 2 and not r.files
    assert not (tmp_path.parent / "evil.py").exists()


def test_apply_preserves_mode(tmp_path):
    f = tmp_path / "s.sh"
    f.write_text("echo a\n")
    f.chmod(0o755)
    run(tmp_path, blk("s.sh", "echo a", "echo b"))
    assert f.stat().st_mode & 0o777 == 0o755
