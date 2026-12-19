"""Compact repo outline: file tree + top-level signatures, under a token budget.

Python uses `ast`; other languages use a regex for common declaration forms.
Deterministic output (sorted) so it forms a stable, cacheable prompt prefix.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from .context import MAX_FILE_CHARS, est_tokens, read_text_file

DECL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\(crate\))?\s+)?(?:async\s+)?"
    r"(?:function\*?|class|interface|type|enum|struct|trait|impl|fn|func|def|module|object|"
    r"const\s+\w+\s*=\s*(?:async\s*)?\(|let\s+\w+\s*=\s*(?:async\s*)?\()\s*[\w$<(]"
)
CODE_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".go", ".rs", ".java", ".kt", ".swift",
            ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".scala", ".lua", ".sh"}
MAX_SIGS_PER_FILE = 40


def _py_sigs(src: str) -> list[str]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out = []

    def sig(fn) -> str:
        a = ast.unparse(fn.args)
        ret = f" -> {ast.unparse(fn.returns)}" if fn.returns else ""
        pre = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
        return f"{pre} {fn.name}({a}){ret}"

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(sig(node))
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            out.append(f"class {node.name}({bases})" if bases else f"class {node.name}")
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append("    " + sig(sub))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    out.append(f"{t.id} = ...")
    return out


def _regex_sigs(src: str) -> list[str]:
    return [ln.rstrip().rstrip("{").rstrip()[:160] for ln in src.splitlines() if DECL.match(ln)]


def signatures(path: Path) -> list[str]:
    if path.suffix not in CODE_EXT | {".py"}:
        return []
    try:
        if path.stat().st_size > MAX_FILE_CHARS:
            return []
        src = read_text_file(path)
    except OSError:
        return []
    if src is None:
        return []
    sigs = _py_sigs(src) if path.suffix == ".py" else _regex_sigs(src)
    return sigs[:MAX_SIGS_PER_FILE]


def build_repo_map(root: Path, files: list[str], budget_tokens: int = 6000) -> str:
    """Full outline if it fits; else paths only for the overflow; else truncated path list."""
    parts: list[str] = []
    used = 0
    overflow: list[str] = []
    for rel in sorted(files):
        sigs = signatures(root / rel)
        chunk = rel + ("\n" + "\n".join("  " + s for s in sigs) if sigs else "")
        t = est_tokens(chunk)
        if used + t > budget_tokens:
            overflow.append(rel)
            continue
        parts.append(chunk)
        used += t
    for rel in overflow:
        t = est_tokens(rel)
        if used + t > budget_tokens:
            parts.append(f"... ({len(files) - len(parts)} more files omitted)")
            break
        parts.append(rel)
        used += t
    return "\n".join(parts)
