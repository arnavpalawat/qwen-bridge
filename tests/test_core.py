import json
import subprocess
import sys
from pathlib import Path

import pytest

from bridge import workspace as ws
from bridge.cli import main
from bridge.client import ConfigError, QwenClient, Usage
from bridge.core import run, summary


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    sh(r, "git", "init", "-q", "-b", "main")
    sh(r, "git", "config", "user.email", "t@t")
    sh(r, "git", "config", "user.name", "t")
    (r / ".gitignore").write_text(".env\n")
    (r / "pkg/__init__.py").write_text("")
    (r / "pkg/calc.py").write_text("def add(a, b):\n    return a - b\n")
    sh(r, "git", "add", "-A")
    sh(r, "git", "commit", "-q", "-m", "init")
    (r / ".env").write_text("SECRET=hunter2\n")
    return r


class Fake:
    """Scripted Qwen: returns queued responses, records every request."""

    def __init__(self, *responses, select=None):
        self.responses = list(responses)
        self.select = select
        self.sent = []
        self.usage = Usage()

    def chat(self, messages, max_tokens, json_schema=None):
        self.sent.append(messages)
        self.usage.calls += 1
        if json_schema is not None:
            return json.dumps(self.select)
        return self.responses.pop(0)


def blk(path, search, replace):
    return f"{path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


FIX = blk("pkg/calc.py", "    return a - b", "    return a + b")
VERIFY = f'{sys.executable} -c "from pkg.calc import add; assert add(2, 3) == 5"'


def test_explicit_paths_edit_verify_accept(repo):
    fake = Fake(FIX)
    res = run("fix add", fake, repo, paths=["pkg/calc.py"], verify_cmd=VERIFY)
    assert res.changed == [("pkg/calc.py", 1, 1, False)] and not res.failures and res.verify == "pass"
    assert "a - b" in (repo / "pkg/calc.py").read_text()  # user tree untouched before accept
    ws.accept(res.run)
    assert "a + b" in (repo / "pkg/calc.py").read_text()
    assert "qwen/" in summary(res, fake.usage) and "qb accept" in summary(res)


def test_paths_relative_to_subdirectory(repo):
    res = run("fix add", Fake(FIX), repo / "pkg", paths=["calc.py"])
    assert res.changed and res.selected[0] == ["pkg/calc.py"]


def test_auto_select(repo):
    fake = Fake(FIX, select={"edit": ["pkg/calc.py", "nope.py"], "read": [".env"]})
    res = run("fix add", fake, repo)
    assert res.selected == (["pkg/calc.py"], [])
    assert res.changed


def test_repair_round_on_miss(repo):
    fake = Fake(blk("pkg/calc.py", "return a * b", "x"), FIX)
    res = run("fix add", fake, repo, paths=["pkg/calc.py"])
    assert res.changed and not res.failures
    assert "SEARCH not found" in fake.sent[1][1]["content"]


def test_verify_failure_triggers_fix(repo):
    wrong = blk("pkg/calc.py", "    return a - b", "    return a * b")
    fix2 = blk("pkg/calc.py", "    return a * b", "    return a + b")
    fake = Fake(wrong, fix2)
    res = run("fix add", fake, repo, paths=["pkg/calc.py"], verify_cmd=VERIFY)
    assert res.verify == "pass"
    assert "AssertionError" in fake.sent[1][1]["content"]


def test_no_changes_cleans_up(repo):
    res = run("noop", Fake("I can't.", "Still no."), repo, paths=["pkg/calc.py"])
    assert not res.changed and res.run.status == "failed"
    assert not res.run.wt.exists()
    assert "qwen/" not in sh(repo, "git", "branch")


def test_exception_cleans_up(repo):
    class Boom(Fake):
        def chat(self, *a, **k):
            raise RuntimeError("network down")
    with pytest.raises(RuntimeError):
        run("x", Boom(), repo, paths=["pkg/calc.py"])
    assert "qwen/" not in sh(repo, "git", "branch")
    assert ws.list_runs(repo)[-1].status == "failed"


def test_secret_never_sent(repo):
    fake = Fake(FIX, FIX, select={"edit": [".env", "pkg/calc.py"], "read": []})
    run("fix add and read .env", fake, repo, read_only=[".env"])
    run("again", Fake(FIX), repo, paths=[".env", "pkg/calc.py"])
    assert "hunter2" not in json.dumps(fake.sent)


def test_cli_list_drop_and_config_error(repo, monkeypatch, capsys):
    res = run("fix add", Fake(FIX), repo, paths=["pkg/calc.py"])
    monkeypatch.chdir(repo)
    assert main(["list"]) == 0 and res.run.run_id in capsys.readouterr().out
    assert main(["diff", "--stat"]) == 0 and "calc.py" in capsys.readouterr().out
    assert main(["drop"]) == 0
    assert main(["accept"]) == 1  # nothing pending
    monkeypatch.delenv("QWEN_BRIDGE_URL", raising=False)
    monkeypatch.delenv("QWEN_BRIDGE_KEY", raising=False)
    with pytest.raises(ConfigError):
        QwenClient()
    assert main(["fix it"]) == 1
