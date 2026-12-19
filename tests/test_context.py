import json
import subprocess
from pathlib import Path

import pytest

from bridge.context import list_repo_files, read_files
from bridge.prompt import edit_messages
from bridge.repomap import build_repo_map
from bridge.selection import filter_selection, select_files


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("MAX = 3\n\nclass Fetcher(Base):\n    def get(self, url: str) -> bytes:\n        pass\n\ndef main():\n    pass\n")
    (tmp_path / "src/util.ts").write_text("export function slug(s: string) {\n  return s\n}\nconst x = 1\n")
    (tmp_path / ".env").write_text("SECRET=hunter2\n")
    (tmp_path / "img.bin").write_bytes(b"\x00\x01\x02")
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    (tmp_path / "ignored.py").write_text("x=1\n")
    return tmp_path


def test_list_repo_files_excludes_secrets_and_ignored(repo):
    files = list_repo_files(repo)
    assert "src/app.py" in files and "src/util.ts" in files
    assert ".env" not in files and "ignored.py" not in files


def test_read_files_skips_and_never_reads_secrets(repo):
    ctx = read_files(repo, ["src/app.py", ".env", "img.bin", "nope.py", "../x"], budget_tokens=10_000)
    assert list(ctx.files) == ["src/app.py"]
    assert set(ctx.skipped) >= {".env", "img.bin", "nope.py", "../x"}
    assert all("hunter2" not in t for t in ctx.files.values())


def test_read_files_budget(repo):
    ctx = read_files(repo, ["src/app.py", "src/util.ts"], budget_tokens=30)
    assert len(ctx.files) == 1 and "budget" in next(iter(ctx.skipped.values()))


def test_repo_map_signatures(repo):
    m = build_repo_map(repo, list_repo_files(repo))
    assert "class Fetcher(Base)" in m
    assert "def get(self, url: str) -> bytes" in m
    assert "MAX = ..." in m
    assert "export function slug(s: string)" in m
    assert "SECRET" not in m


def test_repo_map_budget_falls_back_to_paths(repo):
    m = build_repo_map(repo, ["src/app.py", "src/util.ts"], budget_tokens=12)
    assert "class Fetcher" not in m


def test_filter_selection():
    known = {"a.py", "b.py", "c.py"}
    raw = json.dumps({"edit": ["./a.py", "zzz.py", "../x"], "read": ["a.py", "b.py", ".env"]})
    assert filter_selection(raw, known) == (["a.py"], ["b.py"])
    assert filter_selection("not json", known) == ([], [])
    assert filter_selection('["a.py"]', known) == ([], [])


def test_select_files_uses_schema():
    class Fake:
        def chat(self, messages, max_tokens, json_schema=None):
            assert json_schema is not None and "do it" in messages[-1]["content"]
            return '{"edit": ["a.py"], "read": []}'
    assert select_files(Fake(), "do it", "a.py", {"a.py"}) == (["a.py"], [])


def test_prompt_order_is_cache_friendly():
    from bridge.prompt import select_messages
    msgs = edit_messages("TASK!", "MAP", {"r.py": "R"}, {"e.py": "E"})
    assert "MAP" in msgs[0]["content"]
    user = msgs[1]["content"]
    assert user.index("r.py") < user.index("e.py") < user.index("TASK!")
    # selection and edit passes share an identical first message (cache prefix)
    assert select_messages("other", "MAP")[0] == msgs[0]
