"""Path safety: every path read from or written to the repo goes through here.

Invariants:
- A resolved path is always inside `root` (no `..`, absolute paths, or symlink escapes).
- Secrets and VCS/tool internals are never read (so never sent to Modal) or written.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path, PurePosixPath


class PathRejected(ValueError):
    pass


# Matched against each path component's lowercase name.
DENY_NAME_PATTERNS = (
    ".env", ".env.*", "*.env",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.crt", "*.der", "*.keystore", "*.jks",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*",
    "*secret*", "*credential*", "*password*", "*passwd*",
    "*api_key*", "*apikey*", "*api-key*", "*private_key*", "*private-key*",
    ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".htpasswd",
    "*.tfstate", "*.tfstate.*", "*.sqlite", "*.sqlite3", "*.db",
)
# Matched against any directory component.
DENY_DIRS = {".git", ".qwen-bridge", ".ssh", ".aws", ".gnupg", ".venv", "venv", "node_modules", "__pycache__"}


def is_denied(rel: str | PurePosixPath) -> bool:
    parts = PurePosixPath(rel).parts
    if any(p.lower() in DENY_DIRS for p in parts[:-1]) or (parts and parts[-1].lower() in DENY_DIRS):
        return True
    return any(fnmatch.fnmatch(p.lower(), pat) for p in parts for pat in DENY_NAME_PATTERNS)


def safe_path(root: Path, rel: str) -> Path:
    """Resolve `rel` under `root`, or raise PathRejected."""
    rel = (rel or "").strip()
    if not rel or "\x00" in rel:
        raise PathRejected("empty or invalid path")
    pure = PurePosixPath(rel.replace("\\", "/"))
    if pure.is_absolute() or rel.startswith("~"):
        raise PathRejected(f"absolute path not allowed: {rel}")
    if ".." in pure.parts:
        raise PathRejected(f"parent traversal not allowed: {rel}")
    if is_denied(pure):
        raise PathRejected(f"denylisted path: {rel}")
    root_r = root.resolve()
    target = (root_r / pure).resolve()  # follows symlinks, catching escapes
    try:
        target.relative_to(root_r)
    except ValueError:
        raise PathRejected(f"path escapes repo root: {rel}") from None
    # A symlink inside the repo could point to a denylisted file inside the repo.
    if is_denied(target.relative_to(root_r).as_posix()):
        raise PathRejected(f"denylisted path: {rel}")
    return target
