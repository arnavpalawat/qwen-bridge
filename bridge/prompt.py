"""Prompt construction, ordered for vLLM prefix caching.

Every request starts with the SAME system message (base + repo map), so the
selection pass, edit pass and repair passes share a cached prefix, as do
repeated runs on an unchanged repo. Then: instructions → read-only files →
editable files → task (most volatile last).
"""

from __future__ import annotations

BASE_SYSTEM = "You are an expert software engineer working in the repository outlined below."

EDIT_INSTRUCTIONS = """Make the smallest correct change that fully accomplishes the task, matching the existing code style.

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

SELECT_INSTRUCTIONS = """Choose which existing files must be seen to complete the task below.
Return JSON: {"edit": [files that will likely be modified], "read": [files needed only for reference]}
Choose the minimum set. Use only paths that appear in the repository map. Prefer at most 6 edit and 6 read files.
New files to be created do not need to be listed."""


def system_message(repo_map: str) -> dict:
    return {"role": "system", "content": f"{BASE_SYSTEM}\n\n# REPOSITORY MAP\n{repo_map or '(empty)'}"}


def _fence(rel: str, text: str) -> str:
    return f"--- {rel} ---\n{text}\n--- end {rel} ---"


def edit_messages(task: str, repo_map: str, read_only: dict[str, str], editable: dict[str, str],
                  problems: list[str] | None = None) -> list[dict]:
    sections = [EDIT_INSTRUCTIONS]
    if read_only:
        sections.append("# READ-ONLY FILES\n" + "\n\n".join(_fence(r, t) for r, t in sorted(read_only.items())))
    if editable:
        sections.append("# EDITABLE FILES (current contents)\n" + "\n\n".join(_fence(r, t) for r, t in sorted(editable.items())))
    else:
        sections.append("# EDITABLE FILES\n(none - create new files as needed)")
    sections.append("# TASK\n" + task.strip())
    if problems:
        sections.append(
            "# PREVIOUS ATTEMPT\nYour earlier edits are already applied to the files above, except these problems:\n"
            + "\n".join(f"- {p}" for p in problems)
            + "\nReturn ONLY the edit blocks needed to fix these problems.")
    return [system_message(repo_map), {"role": "user", "content": "\n\n".join(sections)}]


def select_messages(task: str, repo_map: str) -> list[dict]:
    return [system_message(repo_map), {"role": "user", "content": f"{SELECT_INSTRUCTIONS}\n\n# TASK\n{task.strip()}"}]
