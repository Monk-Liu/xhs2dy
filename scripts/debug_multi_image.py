#!/usr/bin/env python3
"""Debug multi-image upload on Douyin picture page."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / ".playwright/dy-profile"
NOTE_DIR = ROOT / "data/exported/666996f9000000001c02b07e"
URL = "https://creator.douyin.com/creator-micro/content/publish/media/picture"


async def snapshot(page, tag: str) -> dict:
    inputs = page.locator('input[type="file"]')
    ic = await inputs.count()
    info = {"file_inputs": ic, "buttons": []}
    for i in range(await page.locator("button").count()):
        t = (await page.locator("button").nth(i).inner_text()).strip().replace("\n", " ")
        if t:
            info["buttons"].append(t)
    for sel in (
        '[class*="picture"] img',
        '[class*="image"] img',
        'img[src*="blob"]',
        'img[src*="douyinpic"]',
    ):
        info[sel] = await page.locator(sel).count()
    print(f"\n=== {tag} ===")
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return info


async def dismiss_cover(page) -> None:
    modal = page.locator(".semi-modal-wrap")
    if await modal.count() == 0:
        return
    try:
        if "封面" in await modal.first.inner_text():
            for i in range(await page.locator(".semi-modal-wrap button").count()):
                b = page.locator(".semi-modal-wrap button").nth(i)
                if (await b.inner_text()).strip() == "保存":
                    await b.click(force=True)
                    await asyncio.sleep(1)
                    return
    except Exception:
        await page.keyboard.press("Escape")


async def main() -> None:
    images = [NOTE_DIR / f"{i:02d}_dy.jpg" for i in range(4)]
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(PROFILE), headless=False, viewport={"width": 1280, "height": 900}, locale="zh-CN"
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, timeout=90000)
        await asyncio.sleep(2)
        await snapshot(page, "initial")

        await page.locator('input[type="file"]').first.set_input_files(str(images[0]))
        await asyncio.sleep(4)
        await dismiss_cover(page)
        await snapshot(page, "after_img1")

        # try add button
        for label in ("继续添加", "添加图片", "添加", "+"):
            btn = page.get_by_text(label, exact=False)
            if await btn.count() > 0:
                print(f"found add button: {label}")
                try:
                    await btn.first.click(timeout=2000)
                    await asyncio.sleep(1)
                except Exception as e:
                    print("click fail", e)

        fi = page.locator('input[type="file"]')
        print("file inputs:", await fi.count())
        for i in range(await fi.count()):
            print(f"  input[{i}] visible:", await fi.nth(i).is_visible())

        target = fi.last
        await target.set_input_files(str(images[1]))
        await asyncio.sleep(5)
        await dismiss_cover(page)
        await snapshot(page, "after_img2")

        await asyncio.sleep(5)
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
