# qwen-bridge (`qb`)

Send a coding task from your terminal to a self-hosted **abliterated Qwen3-Coder-30B-A3B** ([huihui-ai](https://huggingface.co/huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated), Apache-2.0, converted to FP8) on Modal. Edits land as a commit on a throwaway `qwen/<id>` branch. Your working tree is untouched until you `qb accept`.

```
qb "add retry with backoff to fetch()" --verify "pytest -q tests/test_fetch.py"
· selecting files…
· edit: src/fetch.py | read: src/config.py
· generating edits…
· verifying: pytest -q tests/test_fetch.py
qwen/20261219-153012-a1b2
  src/fetch.py  +18/-4
  verify: pass
  qwen: 2 calls · in 9.8k (cached 4.1k) · out 0.6k · 7.9s
next: qb diff 20261219-153012-a1b2 | qb accept … | qb drop …
```

## Pipeline
1. **Snapshot.** Your dirty and untracked files are committed into a git worktree at `.qwen-bridge/wt/<id>` on branch `qwen/<id>`. Your tree and index are not touched. `.venv`, `node_modules` and `.env` are symlinked in so tests can run. They are never sent to Qwen or committed.
2. **Pick files.**
   - With `-f`, the bridge uses those files.
   - Without it, Qwen reads a compact repo map (paths plus signatures) and returns the files it needs, as constrained JSON.
3. **Generate.** Qwen returns SEARCH/REPLACE blocks for edits, or whole contents for new files.
4. **Apply.**
   - Each block must match exactly one place in the file. Matching is exact first, then whitespace-tolerant.
   - A syntax gate checks `.py` and `.json` files before writing.
   - Writes are atomic, and every path is checked against the root guard and the secret denylist.
5. **Repair.** Blocks that didn't apply go back to Qwen once.
6. **Verify.** If you pass `--verify`, the command runs in the worktree with no shell. On failure, the output tail goes back to Qwen for one fix round.
7. **Commit.** Only the files Qwen wrote are committed, never test or build side effects.

Modal is only a stateless model endpoint. It never sees your repo, git, or credentials, just the file text in each prompt.

## Setup
```bash
# 1. Deploy the model (once)
pip install modal && modal setup     # if not already authenticated
modal secret create qwen-bridge QWEN_BRIDGE_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
modal run modal_app.py::quantize     # one-time BF16 -> FP8 conversion into a Modal volume (CPU job)
modal deploy modal_app.py            # prints the endpoint URL

# 2. Shell profile
export QWEN_BRIDGE_URL="https://<workspace>--qwen-bridge-serve.modal.run/v1"
export QWEN_BRIDGE_KEY="<same key as the secret>"

# 3. Install qb (or: uv tool install -e .)
python3 -m venv .venv && .venv/bin/pip install -e . && ln -s "$PWD/.venv/bin/qb" ~/.local/bin/qb
```

## Commands
| command | what it does |
|---|---|
| `qb "task" [-f FILE]… [-r FILE]… [--verify CMD] [--debug]` | Run a task. `-f` marks a file editable and `-r` adds read-only context; without `-f`, Qwen picks the files. |
| `qb diff [ID] [--stat]` | Show Qwen's change, i.e. the diff from the snapshot to the Qwen commit |
| `qb accept [ID]` | Apply the change to your working tree. Tries a plain apply first, then a 3-way merge (which stages). Conflicts are reported, never forced. |
| `qb drop [ID]` | Delete the worktree and branch |
| `qb list` | List runs and their status |
| `qb warm` | Ping the endpoint to absorb the cold start (about 1–3 min) before a real run |

`ID` defaults to the latest run awaiting review, and unique prefixes work. The exit code is 0 for a clean success and 2 when there were changes with failures or verification failed.

## Model
- **Source:** `huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated`, pinned to a commit in `modal_app.py`. It's only published in BF16 (61 GB), which is too big for an L40S.
- **One-time conversion:** `quantize` converts it with llm-compressor's model-free PTQ (`FP8_DYNAMIC`). It works shard by shard on CPU, without loading the model, and writes about 31 GB to the `qwen-bridge-models` volume. It's idempotent; pass `--force` to redo it.
- **Kept in BF16:** the embeddings, `lm_head` and the MoE router gates. Norms are skipped automatically.
- **Version pairing:** vLLM `0.34.0` reads `compressed-tensors` 0.17.x, and llm-compressor `0.12.0.3` writes 0.17.1. Upgrade them together.

## Cost and capacity
- **GPU and model.** An L40S runs FP8 weights (~31 GB) with about 12 GB of KV cache. That gives a 32k context and one or two concurrent requests.
- **Scale-to-zero.** The server shuts down after 2 minutes idle and costs nothing while it's off.
- **Fewer tokens.** Thinking is off, so no tokens go to reasoning, and edits come back as diffs rather than whole files.
- **Prefix caching.** Every request starts with the same system message plus repo map, so vLLM caches it across passes and repeat runs. `qwen: … cached` shows the hit rate.

## Limits
- **Model quality.** A 30B-A3B model is good at well-scoped edits and weaker at cross-cutting refactors.
- **Syntax gate coverage.** Only `.py` and `.json` are checked. Other languages rely on `--verify`.
- **`--verify` trust.** It runs whatever command you give it, as you.
- **Worktree tests.** Tests that need local state beyond `.venv`, `node_modules` and `.env*` may fail inside the worktree.
- **Denylist.** These are never read or written: `.env*`, keys and certificates, `*secret*`, `*credential*`, `*password*`, `*api_key*`, `.npmrc`, `.pypirc`, `.netrc`, DB files, and `.git` and `.ssh` directories.

## Development
```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
```
Debug the outgoing payload with `qb … --debug`, which writes `.qwen-bridge/runs/<id>.payload.jsonl`.
