"""Pass 1: Qwen chooses which files to load, from the repo map. Output is constrained JSON."""

from __future__ import annotations

import json
from typing import Protocol

from .guard import is_denied
from .prompt import select_messages

MAX_EACH = 8

SCHEMA = {
    "type": "object",
    "properties": {
        "edit": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_EACH},
        "read": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_EACH},
    },
    "required": ["edit", "read"],
    "additionalProperties": False,
}


class Completer(Protocol):
    def chat(self, messages: list[dict], max_tokens: int, json_schema: dict | None = None) -> str: ...


def filter_selection(raw: str, known_files: set[str]) -> tuple[list[str], list[str]]:
    """Keep only real, allowed repo files; edit wins over read on overlap."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [], []
    if not isinstance(data, dict):
        return [], []

    def clean(key: str) -> list[str]:
        items = data.get(key) or []
        if not isinstance(items, list):
            return []
        out = []
        for p in items:
            if isinstance(p, str):
                p = p.strip().removeprefix("./")
                if p in known_files and not is_denied(p) and p not in out:
                    out.append(p)
        return out[:MAX_EACH]

    edit = clean("edit")
    read = [p for p in clean("read") if p not in edit]
    return edit, read


def select_files(client: Completer, task: str, repo_map: str, known_files: set[str]) -> tuple[list[str], list[str]]:
    raw = client.chat(select_messages(task, repo_map), max_tokens=300, json_schema=SCHEMA)
    return filter_selection(raw, known_files)
