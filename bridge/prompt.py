"""Prompt construction. Order is fixed for vLLM prefix caching:
system → repo map → read-only files → editable files → task (most volatile last).
"""

from __future__ import annotations

EDIT_SYSTEM = """You are an expert software engineer editing a repository. Make the smallest correct change that fully accomplishes the task, matching the existing code style.

Output ONLY edit blocks in this exact format, one per change:

path/relative/to/repo.ext
<<<<<<< SEARCH
exact lines copied from the current file
=======
replacement lines
>>>>>>> REPLACE

Rules:
- SEARCH must copy existing lines exactly (including indentation) and must match exactly ONE place in the file. Include just enough surrounding lines to be unique; keep it short.
- To create a new file, use an empty SEARCH section and put the whole file in the replacement.
- To delete code, leave the replacement section empty.
- Only edit files shown as EDITABLE, or create new files. Never edit READ-ONLY files.
- Several blocks for the same file are applied top to bottom.
- No explanations. After the blocks you may add at most two short lines of notes."""

SELECT_SYSTEM = """You choose which files an engineer must see to complete a coding task in this repository.
Given the repository map (file paths with top-level signatures) and the task, return JSON:
{"edit": [files that will likely be modified], "read": [files needed only for reference]}
Choose the minimum set. Use only paths that appear in the map. Prefer at most 6 edit files and 6 read files.
New files to be created do not need to be listed."""


def _fence(rel: str, text: str) -> str:
    return f"--- {rel} ---\n{text}\n--- end {rel} ---"


def edit_messages(task: str, repo_map: str, read_only: dict[str, str], editable: dict[str, str]) -> list[dict]:
    sections = []
    if repo_map:
        sections.append("# REPOSITORY MAP\n" + repo_map)
    if read_only:
        sections.append("# READ-ONLY FILES\n" + "\n\n".join(_fence(r, t) for r, t in sorted(read_only.items())))
    if editable:
        sections.append("# EDITABLE FILES\n" + "\n\n".join(_fence(r, t) for r, t in sorted(editable.items())))
    else:
        sections.append("# EDITABLE FILES\n(none - create new files as needed)")
    sections.append("# TASK\n" + task.strip())
    return [{"role": "system", "content": EDIT_SYSTEM}, {"role": "user", "content": "\n\n".join(sections)}]


def select_messages(task: str, repo_map: str) -> list[dict]:
    return [
        {"role": "system", "content": SELECT_SYSTEM},
        {"role": "user", "content": f"# REPOSITORY MAP\n{repo_map}\n\n# TASK\n{task.strip()}"},
    ]


def repair_message(problems: list[str], files: dict[str, str]) -> dict:
    """Follow-up user turn: what failed + current contents of affected files."""
    body = "Some of your edits could not be applied or broke checks:\n" + "\n".join(f"- {p}" for p in problems)
    if files:
        body += "\n\nCurrent contents of the affected files:\n\n" + "\n\n".join(
            _fence(r, t) for r, t in sorted(files.items()))
    body += ("\n\nReturn ONLY corrected edit blocks against the CURRENT contents above "
             "(edits that already succeeded are applied; do not repeat them).")
    return {"role": "user", "content": body}
