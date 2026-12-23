"""Path containment helpers shared by policy.py and bashsafe.py."""

from __future__ import annotations

from pathlib import Path


def resolve_path(raw: str, root: Path) -> Path:
    """Absolute, symlink-resolved path; relative paths are taken from root."""
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = root / p
    return p.resolve(strict=False)


def is_inside(raw: str, root: Path) -> bool:
    root = root.resolve(strict=False)
    try:
        p = resolve_path(raw, root)
    except (RuntimeError, OSError, ValueError):  # ~nosuchuser, odd paths: not provably inside
        return False
    return p == root or root in p.parents
