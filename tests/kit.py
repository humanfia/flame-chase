from __future__ import annotations

from pathlib import Path
from typing import Any

from hmz.runtime.flowing.engine import load_flow

ROOT = Path(__file__).resolve().parent.parent


def loaded(name: str = "flame_chase") -> Any:
    """`<root>:<name>`, as `hmz exec -f` loads an entry from this repository."""
    return load_flow(f"{ROOT}:{name}", caller_globals={})
