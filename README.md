# qwen-bridge (`qb`)

Hand a coding task to your own **Qwen3-Coder-30B-A3B (abliterated, FP8)** running on Modal, straight from the terminal. Qwen's edits land on a throwaway `qwen/<id>` branch. **Your files don't change until you `qb accept`.**

```
$ qb "add a slugify(s) function to textkit/text.py with tests" --verify "pytest -q"
· selecting files…
· edit: textkit/text.py, tests/test_text.py
· generating edits…
· verifying: pytest -q
qwen/20261219-132824-5c70
  tests/test_text.py  +12/-1
  textkit/text.py  +21/-1
  verify: pass
  qwen: 2 calls · in 0.6k (cached 0.0k) · out 0.4k · 5.9s
next: qb diff 20261219-132824-5c70 | qb accept … | qb drop …
```

---

## Daily use

Run these from inside any git repo that has at least one commit.

```bash
qb warm                      # wake the GPU first if it's been idle (~2.5 min cold start)
qb "your task"               # Qwen picks the files, edits them, commits to qwen/<id>
qb diff                      # 1. READ what it changed
qb accept                    # 2a. apply it to your files…
qb drop                      # 2b. …or throw it away
git diff && pytest && git commit   # 3. then check and commit as usual
```

> **Always read `qb diff` before `qb accept`.** Qwen sometimes changes or deletes lines you didn't ask about, including your uncommitted edits.

### Options
| | |
|---|---|
| `-f FILE` | A file Qwen may edit (repeatable). Faster and more reliable than letting it choose. |
| `-r FILE` | A file Qwen can read but not change (repeatable). |
| `--verify "CMD"` | Run your tests on Qwen's version. If they fail, Qwen gets one attempt to fix them. |
| `--debug` | Save the exact prompts sent to `.qwen-bridge/runs/<id>.payload.jsonl` |

```bash
qb "fix the off-by-one in paginate" -f src/pager.py -r src/models.py --verify "pytest -q tests/test_pager.py"
```

### Other commands
| | |
|---|---|
| `qb list` | All runs and their status |
| `qb diff --stat` | Just the list of changed files |
| `qb diff ID`, `qb accept ID`, `qb drop ID` | Act on a specific run instead of the latest; an ID prefix works |

### Reading the summary
| you see | meaning | what to do |
|---|---|---|
| `verify: pass` and no `FAILED` | Clean run (exit code 0) | `qb diff`, then `qb accept` |
| `FAILED …` | Some edits couldn't be applied, even after one retry (exit code 2) | Check `qb diff` and keep what's useful, or `qb drop` and retry with `-f` or a more specific task |
| `verify: fail` | Tests still fail after Qwen's fix attempt (exit code 2) | Drop it, or accept and finish the fix yourself |
| `no changes (cleaned up)` | Qwen produced nothing usable | Rephrase the task or point it at the file with `-f` |

### Tips
- **One focused change per run.** Split big refactors into steps.
- **Run tasks back to back.** The GPU turns off after 2 idle minutes, and waking it takes about 2.5 minutes.
- **Undo an accept:** `git checkout -- <file>`, as long as you hadn't edited that file before the run.

---

## Swarm mode (Claude Code + qb)

Claude splits a job into lots of tiny tasks, Qwen makes the edits, and Claude checks each one.

**Install once** (from this repo):

```bash
ln -s "$PWD/skills/qb-swarm" ~/.claude/skills/qb-swarm
```

**Use it:**

```bash
cd your-project
git commit -am "wip"          # 1. start clean
claude                        # 2. open Claude Code
```
```
/qb-swarm fix the bugs in src/          ← 3. say what you want
```
```bash
git diff                      # 4. look at the result, then commit it yourself
```

Claude shows you a plan and waits for your OK before it starts. Other things to try:

```
/qb-swarm find and fix anything that looks broken
/qb-swarm add docstrings to every public function in textkit/
/qb-swarm add tests for utils.py
```

<details>
<summary>What it does</summary>

1. **Plan.** Claude either audits the code for issues or breaks your request into many small tasks. Each task edits 1–2 files and has its own `--verify`. Tasks are grouped into waves, and no file is edited twice in one wave.
2. **Run.** `skills/qb-swarm/swarm.py` runs a wave of `qb` tasks, 4 at a time (the endpoint's limit), starting each one a few seconds apart.
3. **Review.** Claude reads every `qb diff`. It accepts only runs that stay on task and pass verify, and drops the rest. Each failed task gets one sharper retry; after a second failure it goes on a list for you.
4. **Finish.** Claude runs the full test suite and reports what was accepted, dropped and left for you. **It never commits.**

You can also run the runner by itself: `python3 skills/qb-swarm/swarm.py tasks.jsonl`. Its docstring describes the task format.
</details>

---

## How it works

```
qb "task"
 1 Snapshot   your dirty + untracked files → git worktree .qwen-bridge/wt/<id> on branch qwen/<id>
 2 Pick files -f given? use them : Qwen reads a repo outline (paths + signatures) and picks
 3 Generate   Qwen returns small SEARCH/REPLACE edits (whole contents only for new files)
 4 Apply      each edit must match exactly one spot · .py/.json syntax check · atomic writes
 5 Repair     edits that didn't apply go back to Qwen once
 6 Verify     --verify runs in the worktree; on failure, the output goes back to Qwen once
 7 Commit     only files Qwen wrote → qwen/<id>  (test/build artifacts never included)
```

- **Your working tree and index are never touched before `qb accept`.** Accept applies only Qwen's diff. Conflicts are reported, never forced.
- **Secrets are never sent or written.** That covers `.env*`, keys and certificates, `*secret*`, `*credential*`, `*password*`, `*api_key*`, `.npmrc`, `.pypirc`, `.netrc`, DB files, and the `.git` and `.ssh` directories. Every other file Qwen reads is sent to your Modal endpoint.
- **Modal only runs the model.** It never sees your repo, git, or credentials, just the text of each prompt.
- **Local test state.** `.venv`, `node_modules` and `.env` are symlinked into the worktree so `--verify` can run. They're never committed.

---

## Setup (once)

Requires **Python 3.11+**, git, and a Modal account.

Run from this repo, in this order. Modal won't start any part of the app until the secret exists.

```bash
# 0. Install
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
ln -sf "$PWD/.venv/bin/qb" /usr/local/bin/qb          # any directory on your PATH works

# 1. Log into Modal (opens a browser). Keep it on ONE line.
.venv/bin/python -m modal token new --profile <name>

# 2. Endpoint key: creates the Modal secret and saves it to ~/.zshenv without printing it
zsh scripts/make-key.sh

# 3. One-time model conversion, BF16 (61 GB) -> FP8 (31 GB); about 30-40 min, CPU only
.venv/bin/python -m modal run modal_app.py::quantize

# 4. Deploy; this prints the endpoint URL
.venv/bin/python -m modal deploy modal_app.py
echo 'export QWEN_BRIDGE_URL="https://<workspace>--qwen-bridge-serve.us-east.modal.run/v1"' >> ~/.zshenv

# 5. Open a new terminal, then:
qb warm        # should print: models: qwen-coder
```

The URL and key go in `~/.zshenv` rather than `~/.zshrc`, because zsh loads `~/.zshenv` for every shell, including non-interactive ones.

---

## Model and cost

- **Weights:** `huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated` (Apache-2.0), pinned to a commit in `modal_app.py`.
- **Conversion:** `quantize` converts the weights once with llm-compressor's model-free PTQ (`FP8_DYNAMIC`), shard by shard on CPU. The embeddings, `lm_head` and MoE router gates stay in BF16. The job is idempotent; pass `--force` to redo it. Downloads retry and resume from what's already cached.
- **Serving:** vLLM `0.34.0` on one **L40S**: 32k context, prefix caching, scale-to-zero after 2 minutes idle. It costs about $2/hr while warm and nothing while off.
- **Version pairing:** vLLM `0.34.0` reads `compressed-tensors` 0.17.x and llm-compressor `0.12.0.3` writes 0.17.1. Upgrade them together.
- **Access:** the endpoint requires `QWEN_BRIDGE_KEY`; requests without it get `401`.

## Limits
- **Model size:** a 30B-A3B model is good at well-scoped edits and weaker at large cross-file refactors.
- **Syntax gate:** only `.py` and `.json` are checked. Other languages rely on `--verify`.
- **`--verify` trust:** it runs the command you give it, as you.
- **Worktree state:** tests that need local state beyond `.venv`, `node_modules` and `.env*` may fail inside the worktree.

## Troubleshooting
| problem | fix |
|---|---|
| `qb: command not found` | Run the `ln -sf … /usr/local/bin/qb` from setup, then open a new terminal. |
| `set QWEN_BRIDGE_URL … and QWEN_BRIDGE_KEY` | The variables aren't loaded. Check `~/.zshenv` and open a new terminal. |
| `not inside a git repository` / `no commits yet` | Run from inside a repo with at least one commit. |
| First call times out | It was a cold start. Run `qb warm` and try again. |
| `401` | The key in `~/.zshenv` doesn't match the Modal secret. Re-run `scripts/make-key.sh` after removing the old line. |
| `Secret 'qwen-bridge' not found` | Do setup step 2 on the active Modal profile (`modal profile current`). |
| Long commands break when pasted | Keep each command on one line, or use the scripts. |

## Development
```bash
.venv/bin/pytest -q        # 55 tests; the Qwen client and qb are mocked
```
Code map:
- **`bridge/cli.py`**: the `qb` front end.
- **`core.py`**: the pipeline.
- **`workspace.py`**: git snapshot, worktree, accept and drop.
- **`guard.py`**: path safety and the secret denylist.
- **`parse.py` / `apply.py`**: the edit format and applying edits.
- **`context.py` / `repomap.py` / `selection.py`**: what Qwen gets to see.
- **`prompt.py`**: prompt layout, ordered for vLLM's prefix cache.
- **`client.py`**: the vLLM client.
- **`modal_app.py`**: conversion and serving.
