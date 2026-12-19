"""Strict parser for SEARCH/REPLACE edit blocks.

Grammar (one or more blocks; text outside blocks is the model's note):

    path/to/file.py
    <<<<<<< SEARCH
    exact existing lines        (empty => create/overwrite whole file)
    =======
    replacement lines
    >>>>>>> REPLACE

Malformed blocks are reported as errors, never guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SEARCH = re.compile(r"^\s*<{5,9} ?SEARCH\s*$")
DIVIDER = re.compile(r"^\s*={5,9}\s*$")
REPLACE = re.compile(r"^\s*>{5,9} ?REPLACE\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Edit:
    path: str
    search: str
    replace: str
    index: int  # position in the model output, for error reporting


@dataclass
class ParseResult:
    edits: list[Edit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    note: str = ""


def _clean_path(line: str) -> str:
    s = line.strip().strip("`*").strip()
    for prefix in ("# ", "// ", "-- ", "File: ", "file: ", "Path: ", "path: "):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    return s.strip("`*:").strip()


def parse(text: str) -> ParseResult:
    out = ParseResult()
    lines = text.splitlines()
    note: list[str] = []
    i, n = 0, len(lines)
    last_text: str | None = None  # most recent non-fence, non-empty line outside blocks
    while i < n:
        line = lines[i]
        if not SEARCH.match(line):
            if line.strip() and not FENCE.match(line):
                last_text = line
                note.append(line)
            i += 1
            continue
        idx = len(out.edits) + len(out.errors)
        path = _clean_path(last_text) if last_text else ""
        if note and last_text is not None and note[-1] is last_text:
            note.pop()  # the path line is not part of the note
        last_text = None
        i += 1
        search: list[str] = []
        while i < n and not DIVIDER.match(lines[i]) and not REPLACE.match(lines[i]) and not SEARCH.match(lines[i]):
            search.append(lines[i])
            i += 1
        if i >= n or not DIVIDER.match(lines[i]):
            out.errors.append(f"block {idx} ({path or '?'}): missing ======= divider")
            continue
        i += 1
        replace: list[str] = []
        while i < n and not REPLACE.match(lines[i]) and not SEARCH.match(lines[i]):
            replace.append(lines[i])
            i += 1
        if i >= n or not REPLACE.match(lines[i]):
            out.errors.append(f"block {idx} ({path or '?'}): missing >>>>>>> REPLACE")
            continue
        i += 1
        if not path:
            out.errors.append(f"block {idx}: no file path before <<<<<<< SEARCH")
            continue
        out.edits.append(Edit(path, "\n".join(search), "\n".join(replace), idx))
    out.note = "\n".join(note).strip()
    return out
