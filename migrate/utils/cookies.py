from __future__ import annotations


def parse_cookie_header(cookie_str: str) -> list[dict]:
    cookies: list[dict] = []
    for part in cookie_str.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies.append(
            {
                "name": name.strip(),
                "value": value.strip(),
                "domain": ".xiaohongshu.com",
                "path": "/",
            }
        )
    return cookies
