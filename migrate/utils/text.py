from __future__ import annotations

import re


def extract_tags(text: str) -> list[str]:
    """从正文中提取 #话题 标签。"""
    return list(dict.fromkeys(re.findall(r"#([^\s#]+)", text)))
