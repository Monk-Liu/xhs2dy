#!/usr/bin/env python3
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

from migrate.browser.dy_publish import _upload_images
from migrate.models import MediaItem, NoteRecord, NoteType

ROOT = Path(__file__).resolve().parents[1]
NOTE_DIR = ROOT / "data/exported/666996f9000000001c02b07e"


async def main() -> None:
    paths = sorted(NOTE_DIR.glob("[0-9][0-9]_dy.jpg"))
    note = NoteRecord(
        note_id="test",
        source_url="",
        note_type=NoteType.IMAGE,
        title="BASI L1结业",
        content="",
        tags=[],
        media=[MediaItem(url="", local_path=str(p), kind="image") for p in paths],
    )
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(ROOT / ".playwright/dy-profile"), headless=False, viewport={"width": 1280, "height": 900}, locale="zh-CN"
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await _upload_images(page, "https://creator.douyin.com", paths, note)
        print("upload ok, images:", await page.locator('img[src*="blob"]').count())
        await asyncio.sleep(5)
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
