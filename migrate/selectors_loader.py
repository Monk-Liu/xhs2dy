"""Load platform UI selectors from YAML (override defaults when pages change)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

SELECTORS_DIR = Path(__file__).resolve().parent / "selectors"


@lru_cache(maxsize=8)
def load_selectors(name: str) -> dict[str, Any]:
    """Load selectors by platform name: ``douyin`` or ``xhs``."""
    path = SELECTORS_DIR / f"{name}.yaml"
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return {}
    return raw


def get_selector(platform: str, *keys: str, default: str = "") -> str:
    """Nested lookup, e.g. get_selector('douyin', 'publish', 'publish_button')."""
    node: Any = load_selectors(platform)
    for key in keys:
        if not isinstance(node, dict):
            return default
        node = node.get(key)
    if isinstance(node, str):
        return node
    return default


def get_list(platform: str, *keys: str) -> list[str]:
    node: Any = load_selectors(platform)
    for key in keys:
        if not isinstance(node, dict):
            return []
        node = node.get(key)
    if isinstance(node, list):
        return [str(x) for x in node]
    return []
