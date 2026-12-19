"""The engine: snapshot → select → generate → apply → (repair) → verify → (repair) → commit."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import workspace as ws
from .apply import ApplyResult, apply_edits
from .context import est_tokens, list_repo_files, read_files
from .parse import parse
from .prompt import edit_messages
from .repomap import build_repo_map
from .selection import Completer, select_files
from .verify import run_verify

MAX_MODEL_LEN = 32768       # must match modal_app.py
EDIT_MAX_TOKENS = 6144      # output budget per edit call
MAP_BUDGET = 4000           # repo map tokens
PROMPT_OVERHEAD = 1500      # instructions + task + fences


@dataclass
class RunResult:
    run: ws.Run
    changed: list[tuple[str, int, int, bool]] = field(default_factory=list)  # path, +, -, new
    failures: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    selected: tuple[list[str], list[str]] = ((), ())
    verify: str | None = None   # None | "pass" | "fail"
    verify_tail: str = ""
    note: str = ""


def _to_repo_rel(root: Path, cwd: Path, p: str) -> str:
    """User-facing paths are relative to their cwd; convert to repo-relative (no resolution of symlinks)."""
    abs_p = Path(os.path.normpath(cwd / p)) if not os.path.isabs(p) else Path(os.path.normpath(p))
    try:
        return abs_p.relative_to(root).as_posix()
    except ValueError:
        return p  # leave as-is; the guard will reject it


def _failures_text(res: ApplyResult, parse_errors: list[str], truncated: bool) -> list[str]:
    out = [f"{f.edit.path} (block {f.edit.index}): {f.reason}" for f in res.failures]
    out += parse_errors
    if truncated:
        out.append("output was cut off at the token limit; send fewer, shorter blocks")
    return out


def run(
    task: str,
    client: Completer,
    cwd: Path | None = None,
    paths: list[str] | None = None,
    read_only: list[str] | None = None,
    verify_cmd: str | None = None,
    log: Callable[[str], None] = lambda s: None,
    debug: bool = False,
) -> RunResult:
    cwd = (cwd or Path.cwd()).resolve()
    run_ = ws.create(cwd, task)
    root, wt = Path(run_.root), run_.wt
    result = RunResult(run_)
    written: set[str] = set()
    try:
        files = list_repo_files(wt)
        repo_map = build_repo_map(wt, files, MAP_BUDGET)
        file_budget = MAX_MODEL_LEN - EDIT_MAX_TOKENS - est_tokens(repo_map) - PROMPT_OVERHEAD

        # 1. choose files
        if paths:
            edit = [_to_repo_rel(root, cwd, p) for p in paths]
            read = [_to_repo_rel(root, cwd, p) for p in (read_only or [])]
        else:
            log("selecting files…")
            edit, read = select_files(client, task, repo_map, set(files))
            read += [_to_repo_rel(root, cwd, p) for p in (read_only or []) if p not in read]
        result.selected = (edit, read)
        log(f"edit: {', '.join(edit) or '(new files only)'}" + (f" | read: {', '.join(read)}" if read else ""))

        def load():
            # editable first so they win the budget; read-only fills what's left
            e = read_files(wt, edit, file_budget)
            used = sum(est_tokens(t) for t in e.files.values())
            r = read_files(wt, [p for p in read if p not in e.files], file_budget - used)
            result.skipped.update({k: v for k, v in {**e.skipped, **r.skipped}.items() if v != "not found" or k not in edit})
            return e.files, r.files

        def generate_and_apply(problems: list[str] | None) -> list[str]:
            editable, ro = load()
            msgs = edit_messages(task, repo_map, ro, editable, problems)
            if debug:
                dbg = root / ws.STATE_DIR / "runs" / f"{run_.run_id}.payload.jsonl"
                with dbg.open("a") as f:
                    f.write(json.dumps(msgs) + "\n")
            if hasattr(client, "usage"):
                client.usage.truncated = False
            text = client.chat(msgs, max_tokens=EDIT_MAX_TOKENS)
            parsed = parse(text)
            if parsed.note:
                result.note = parsed.note[:300]
            res = apply_edits(wt, parsed.edits)
            written.update(rel for rel, fr in res.files.items() if fr.written)
            for rel, fr in res.files.items():
                if fr.created and rel not in edit:
                    edit.append(rel)  # new files become editable for repair rounds
            truncated = bool(getattr(getattr(client, "usage", None), "truncated", False))
            if not parsed.edits and not parsed.errors:
                return ["no edit blocks were produced"]
            return _failures_text(res, parsed.errors, truncated)

        # 2. generate + apply, one repair round for misses
        log("generating edits…")
        problems = generate_and_apply(None)
        if problems:
            log(f"repairing {len(problems)} problem(s)…")
            problems = generate_and_apply(problems)
        result.failures = problems

        # 3. verify, one repair round for failures
        if verify_cmd:
            log(f"verifying: {verify_cmd}")
            ok, tail = run_verify(verify_cmd, wt)
            if not ok:
                log("verify failed; asking Qwen to fix…")
                fix_problems = [f"verification command `{verify_cmd}` failed. Output tail:\n{tail}"]
                result.failures = generate_and_apply(fix_problems)
                ok, tail = run_verify(verify_cmd, wt)
            result.verify = "pass" if ok else "fail"
            result.verify_tail = "" if ok else tail

        # 4. commit
        title = task.strip().splitlines()[0][:72]
        if not ws.commit(run_, f"qwen: {title}\n\n{task.strip()}", sorted(written)):
            ws.drop(run_)
            run_.status = "failed"
            ws.save(run_)
            return result
        numstat = ws.out(root, "diff", "--numstat", run_.base, run_.final)
        new_files = set(ws.out(root, "diff", "--name-only", "--diff-filter=A", run_.base, run_.final).splitlines())
        for line in numstat.splitlines():
            a, r, p = line.split("\t", 2)
            result.changed.append((p, int(a) if a != "-" else 0, int(r) if r != "-" else 0, p in new_files))
        return result
    except BaseException:
        ws.drop(run_)
        run_.status = "failed"
        ws.save(run_)
        raise


def summary(res: RunResult, usage=None) -> str:
    r = res.run
    lines = []
    if not res.changed:
        lines.append(f"run {r.run_id}: no changes (cleaned up)")
    else:
        lines.append(f"{r.branch}")
        for p, a, d, new in res.changed:
            lines.append(f"  {p}  {'new ' if new else ''}+{a}/-{d}")
    for f in res.failures:
        lines.append(f"  FAILED {f.splitlines()[0][:160]}")
    for p, why in res.skipped.items():
        lines.append(f"  skipped {p}: {why}")
    if res.verify:
        lines.append(f"  verify: {res.verify}")
        if res.verify_tail:
            lines += ["    " + l for l in res.verify_tail.splitlines()[-15:]]
    if res.note:
        lines.append(f"  note: {res.note.splitlines()[0][:160]}")
    if usage is not None:
        lines.append(f"  qwen: {usage.calls} calls · in {usage.prompt/1000:.1f}k (cached {usage.cached/1000:.1f}k) "
                     f"· out {usage.completion/1000:.1f}k · {usage.seconds:.1f}s")
    if res.changed:
        lines.append(f"next: qb diff {r.run_id} | qb accept {r.run_id} | qb drop {r.run_id}")
    return "\n".join(lines)
