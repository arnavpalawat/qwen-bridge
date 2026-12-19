"""Read repo files for the prompt. Everything goes through guard.safe_path."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .guard import PathRejected, is_denied, safe_path

MAX_FILE_CHARS = 60_000      # ~17k tokens; larger files are skipped, not truncated
CHARS_PER_TOKEN = 3.5        # rough estimate for code


def est_tokens(s: str) -> int:
    return int(len(s) / CHARS_PER_TOKEN) + 1


@dataclass
class Context:
    files: dict[str, str] = field(default_factory=dict)   # rel -> text
    skipped: dict[str, str] = field(default_factory=dict)  # rel -> reason


def list_repo_files(root: Path) -> list[str]:
    """Tracked + untracked-but-not-ignored files, minus denylisted ones."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, check=True,
    ).stdout.decode("utf-8", "replace")
    return sorted({p for p in out.split("\0") if p and not is_denied(p) and (root / p).is_file()})


def read_text_file(path: Path) -> str | None:
    """Return text, or None for binary / non-utf8."""
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def read_files(root: Path, rels: list[str], budget_tokens: int) -> Context:
    ctx = Context()
    used = 0
    for rel in dict.fromkeys(rels):  # dedupe, keep order
        try:
            p = safe_path(root, rel)
        except PathRejected as e:
            ctx.skipped[rel] = str(e)
            continue
        key = p.relative_to(root.resolve()).as_posix()
        if not p.is_file():
            ctx.skipped[key] = "not found"
            continue
        text = read_text_file(p)
        if text is None:
            ctx.skipped[key] = "binary or non-utf8"
            continue
        if len(text) > MAX_FILE_CHARS:
            ctx.skipped[key] = f"too large ({len(text)} chars)"
            continue
        t = est_tokens(text)
        if used + t > budget_tokens:
            ctx.skipped[key] = "context budget exceeded"
            continue
        ctx.files[key] = text
        used += t
    return ctx
