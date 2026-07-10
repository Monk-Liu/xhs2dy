#!/usr/bin/env python3
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
URL = "https://creator.douyin.com/creator-micro/content/publish/media/picture"
FILES = {
    "orig": ROOT / "data/exported/666996f9000000001c02b07e/00.jpg",
    "dy": ROOT / "data/exported/666996f9000000001c02b07e/00_dy.jpg",
}


async def try_upload(page, label: str, path: Path, input_idx: int) -> None:
    print(f"\n=== {label} via input[{input_idx}] ===")
    await page.goto(URL, timeout=90000)
    await asyncio.sleep(2)
    inputs = page.locator('input[type="file"]')
    n = await inputs.count()
    print("inputs:", n)
    for i in range(n):
        acc = await inputs.nth(i).get_attribute("accept")
        print(f"  [{i}] accept={acc!r}")

    toast_before = set()
    for sel in (".semi-toast-content", ".semi-toast-body"):
        loc = page.locator(sel)
        for i in range(await loc.count()):
            t = (await loc.nth(i).inner_text()).strip()
            if t:
                toast_before.add(t)

    await inputs.nth(input_idx).set_input_files(str(path))
    await asyncio.sleep(5)

    for sel in (".semi-toast-content", ".semi-toast-body"):
        loc = page.locator(sel)
        for i in range(await loc.count()):
            t = (await loc.nth(i).inner_text()).strip()
            if t and t not in toast_before:
                print("NEW TOAST:", t)

    print("blob imgs:", await page.locator('img[src*="blob"]').count())
    body = await page.locator("body").inner_text()
    print("设置封面:", "设置封面" in body)
    await page.screenshot(path=str(ROOT / f"data/debug/upload_test_{label}_{input_idx}.png"), full_page=True)


async def main() -> None:
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(ROOT / ".playwright/dy-profile"), headless=False, viewport={"width": 1280, "height": 900}, locale="zh-CN"
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        for name, path in FILES.items():
            await try_upload(page, name, path, 0)
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
