#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from playwright.async_api import async_playwright

from migrate.browser.dy_publish import _count_uploaded_images, _save_cover_if_needed, _upload_one_picture

logging.basicConfig(level=logging.INFO)
ROOT = Path(__file__).resolve().parents[1]
IMAGES = [ROOT / f"data/exported/666996f9000000001c02b07e/{i:02d}_dy.jpg" for i in range(4)]
URL = "https://creator.douyin.com/creator-micro/content/publish/media/picture"


async def main() -> None:
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(ROOT / ".playwright/dy-profile"), headless=False, viewport={"width": 1280, "height": 900}, locale="zh-CN"
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, timeout=90000)
        await asyncio.sleep(3)
        print("initial blobs", await _count_uploaded_images(page))
        print("body has 点击上传", "点击上传" in await page.locator("body").inner_text())

        for i, img in enumerate(IMAGES):
            print(f"\n--- upload {i} {img.name} ---")
            try:
                await _upload_one_picture(page, img, index=i)
                print("ok, blobs", await _count_uploaded_images(page))
            except Exception as e:
                print("FAIL", e)
                await page.screenshot(path=str(ROOT / f"data/debug/fail_{i}.png"), full_page=True)
                break

        await asyncio.sleep(3)
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
