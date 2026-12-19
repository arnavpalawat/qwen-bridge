---
name: qb-swarm
description: Offload code changes to the user's self-hosted Qwen through qb (qwen-bridge) in parallel. Claude either audits the code for issues or breaks a broad request into many tiny, file-scoped qb tasks, runs them in waves, reviews every diff, and accepts only clean ones. Use when the user says /qb-swarm, "swarm qb", "have qwen fix these", or asks to farm out many small edits to qb.
---

# qb-swarm

You are the planner and reviewer; Qwen (via `qb`) is the typist. Your job is to turn the
request into many small, unambiguous edits, run them through `qb`, and let only clean,
on-task diffs reach the user's working tree. You never commit or push.

Runner: `python3 ~/.claude/skills/qb-swarm/swarm.py TASKS.jsonl` (see its docstring).

## 0. Preflight (do all before planning)

1. `git rev-parse --show-toplevel` — work from the repo root.
2. `git status --porcelain` — if not empty, stop and ask the user to commit or stash first.
   Accepted runs land as uncommitted changes, and Qwen can touch uncommitted lines; a clean
   start makes the final `git diff` exactly the swarm's work.
3. Start `qb warm` with `run_in_background: true` right away — a cold GPU takes ~2.5 min,
   which overlaps with your planning.
4. Find the test command (pytest, npm test, go test, …) and how to run a single test file.

## 1. Build the task list

Two entry modes:

- **Audit** ("find issues", "clean up X", no concrete task): read the relevant code yourself
  and list concrete defects with `file:line` — bugs, missing error handling, dead code,
  duplicated logic, missing tests, unclear names. Only list things you have verified in the
  code. Skip style churn and anything needing a design decision (ask the user about those).
- **Decompose** (a broad goal): map which files and functions the goal touches, then split it
  into the smallest independent edits.

Every task must be something a 30B model gets right on the first try:

- **One change, 1–2 editable files, ≲80 changed lines.** Always set `files`; never let Qwen pick.
- **Self-contained wording.** Name the exact function/class, the behaviour wanted, signatures,
  and edge cases. Qwen sees only the listed files plus a repo outline — not this conversation.
- **`read`** for files it must look at but not change (types, callers, the code under test).
- **`verify`**: a focused command (`pytest -q tests/test_x.py`) whenever tests exist. Tests for
  new behaviour can be their own task in a later wave, verified against the earlier change.

**Waves.** No file may be edited by two tasks in the same wave (parallel runs start from the
same snapshot, so both diffs would collide on accept). A task that depends on another task's
result goes in a later wave. Aim for wide waves.

Show the user the plan — a numbered list grouped by wave, one line per task with its files —
and wait for a go-ahead, unless they already said to just run it.

## 2. Run a wave

Write the wave to the session scratchpad as JSONL (one object per line; use a JSON encoder
or careful escaping), then from the repo root:

```bash
python3 ~/.claude/skills/qb-swarm/swarm.py <scratchpad>/wave1.jsonl
```

Run it in the background if the wave has more than ~4 tasks, and wait for the notification.
It prints one line per task (`ok`, `needs-review`, `no-change`, `error`) and writes
`wave1.out/results.json` plus a full log per task. It never accepts or drops anything.

## 3. Review every run (never accept unread)

For each run with a `run_id`, read `qb diff <id>`. Accept (`qb accept <id>`) only if **all** hold:

- it changes only the task's files, and does what the task said — nothing more;
- no deleted or rewritten lines outside the task's scope;
- `verify: pass` when a verify command was set, and no `FAILED` lines in the summary;
- it is correct by your own reading (logic, edge cases, imports, no hallucinated APIs).

Otherwise `qb drop <id>`. Accept runs one at a time. If an accept reports a conflict or a
3-way merge, stop and inspect `git diff` / `git status` before going on.

`no-change` and `error` runs left nothing behind (read the log for why).

**Retry once:** rewrite a failed task more specifically (smaller scope, exact names, add
`read` context, quote the offending output) and put it in the next wave. If it fails twice,
don't retry again and don't silently do it yourself — list it for the user.

Then plan the next wave; later waves see everything accepted so far.

## 4. Finish

1. Run the full test suite once on the working tree.
2. `qb list` — make sure no run of this swarm is still `committed` (unreviewed); drop leftovers.
3. Report: accepted tasks (one line each), dropped/failed tasks and why, anything needing the
   user's decision, test result, and `git diff --stat`. Leave committing to the user.

## Limits to keep in mind

- The endpoint serves 4 requests at once; the runner defaults to `--jobs 4`. Extra tasks queue.
- Each qb run makes 1–3 model calls (generate, repair, verify-fix): roughly 10–60 s warm.
- The GPU scales to zero after 2 idle minutes; start the next wave promptly.
- Secrets (`.env*`, keys, …) are never sent to Qwen, so tasks that need them will fail.
