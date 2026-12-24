"""Small SQLAlchemy typing helpers."""

from __future__ import annotations

from typing import Any


def rowcount(result: Any) -> int:
    """Return the affected-row count of a DML result (cursor result at runtime)."""
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["rowcount"]
