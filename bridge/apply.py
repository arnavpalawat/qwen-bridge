"""Apply parsed edits to files under a root directory.

Per file: edits apply in order to an in-memory copy; each non-empty SEARCH must
match exactly one place (exact lines first, then whitespace-tolerant). If the
result fails the syntax gate, the file is not written and all its blocks fail.
Writes are atomic (temp file + rename).
"""

from __future__ import annotations

import ast
import difflib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .guard import PathRejected, safe_path
from .parse import Edit


@dataclass
class BlockFailure:
    edit: Edit
    reason: str


@dataclass
class FileResult:
    path: str
    added: int = 0
    removed: int = 0
    created: bool = False
    written: bool = False


@dataclass
class ApplyResult:
    files: dict[str, FileResult] = field(default_factory=dict)
    failures: list[BlockFailure] = field(default_factory=list)


def _find(hay: list[str], needle: list[str], key) -> list[int]:
    k = len(needle)
    nk = [key(x) for x in needle]
    return [i for i in range(len(hay) - k + 1) if [key(x) for x in hay[i:i + k]] == nk]


def _indent(s: str) -> str:
    return s[: len(s) - len(s.lstrip())]


def _apply_one(content: str, edit: Edit) -> str:
    """Return new content or raise ValueError(reason)."""
    hay = content.split("\n")
    needle = edit.search.split("\n")
    # Trim blank lines at block edges; models often add them.
    while needle and not needle[0].strip():
        needle.pop(0)
    while needle and not needle[-1].strip():
        needle.pop()
    if not needle:
        raise ValueError("SEARCH is blank")
    repl = edit.replace.split("\n") if edit.replace else []

    hits = _find(hay, needle, lambda x: x)
    if len(hits) > 1:
        raise ValueError(f"SEARCH matches {len(hits)} places; add more context")
    if not hits:
        hits = _find(hay, needle, lambda x: x.strip())
        if len(hits) > 1:
            raise ValueError(f"SEARCH matches {len(hits)} places (whitespace-insensitive); add more context")
        if not hits:
            raise ValueError("SEARCH not found")
        # Re-indent replacement by the indentation delta of the first non-blank line.
        i = hits[0]
        want, got = _indent(hay[i]), _indent(needle[0])
        if want != got:
            if want.startswith(got):
                extra = want[len(got):]
                repl = [extra + r if r.strip() else r for r in repl]
            elif got.startswith(want):
                cut = len(got) - len(want)
                repl = [r[cut:] if r[:cut].strip() == "" else r for r in repl]
    i = hits[0]
    return "\n".join(hay[:i] + repl + hay[i + len(needle):])


def syntax_error(path: str, content: str) -> str | None:
    if path.endswith(".py"):
        try:
            ast.parse(content)
        except SyntaxError as e:
            return f"python syntax error line {e.lineno}: {e.msg}"
    elif path.endswith(".json"):
        try:
            json.loads(content)
        except json.JSONDecodeError as e:
            return f"json error line {e.lineno}: {e.msg}"
    return None


def _atomic_write(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = target.stat().st_mode & 0o777 if target.exists() else None
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".qb-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def apply_edits(root: Path, edits: list[Edit]) -> ApplyResult:
    res = ApplyResult()
    by_file: dict[str, list[Edit]] = {}
    for e in edits:
        by_file.setdefault(e.path, []).append(e)

    for rel, file_edits in by_file.items():
        try:
            target = safe_path(root, rel)
        except PathRejected as ex:
            res.failures += [BlockFailure(e, str(ex)) for e in file_edits]
            continue
        rel = target.relative_to(root.resolve()).as_posix()
        exists = target.is_file()
        try:
            original = target.read_text(encoding="utf-8") if exists else None
        except UnicodeDecodeError:
            res.failures += [BlockFailure(e, "file is not utf-8 text") for e in file_edits]
            continue

        content = original
        applied: list[Edit] = []
        for e in file_edits:
            if not e.search.strip():
                content = e.replace + ("\n" if e.replace and not e.replace.endswith("\n") else "")
                applied.append(e)
                continue
            if content is None:
                res.failures.append(BlockFailure(e, "file does not exist (use empty SEARCH to create)"))
                continue
            try:
                content = _apply_one(content, e)
                applied.append(e)
            except ValueError as ex:
                res.failures.append(BlockFailure(e, str(ex)))

        if not applied or content == original:
            continue
        err = syntax_error(rel, content)
        if err:
            res.failures += [BlockFailure(e, f"rejected: {err}") for e in applied]
            continue
        _atomic_write(target, content)
        old = (original or "").splitlines()
        new = content.splitlines()
        fr = res.files.setdefault(rel, FileResult(rel, created=not exists))
        for line in difflib.unified_diff(old, new, lineterm="", n=0):
            if line.startswith("+") and not line.startswith("+++"):
                fr.added += 1
            elif line.startswith("-") and not line.startswith("---"):
                fr.removed += 1
        fr.written = True
    return res
