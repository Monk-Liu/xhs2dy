#!/usr/bin/env python3
"""Debug Douyin picture publish UI — dumps buttons/text and screenshots."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / ".playwright/dy-profile"
NOTE_DIR = ROOT / "data/exported/666996f9000000001c02b07e"
OUT = ROOT / "data/debug"
PUBLISH_URL = "https://creator.douyin.com/creator-micro/content/publish/media/picture"


async def dump_page(page, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    buttons = page.locator("button")
    btn_texts = []
    for i in range(await buttons.count()):
        try:
            t = (await buttons.nth(i).inner_text()).strip().replace("\n", " ")
            if t:
                btn_texts.append(t)
        except Exception:
            pass
    body = await page.locator("body").inner_text()
    info = {
        "url": page.url,
        "buttons": btn_texts,
        "body_snippet": body[:4000],
        "has_仅自己可见": "仅自己可见" in body,
        "has_发布成功": "发布成功" in body,
        "has_谁可以看": "谁可以看" in body,
    }
    (OUT / f"{name}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== {name} ===")
    print(f"URL: {page.url}")
    print("Buttons:", btn_texts[-20:])


async def main() -> None:
    images = sorted(NOTE_DIR.glob("*_dy.jpg")) or sorted(NOTE_DIR.glob("*.jpg"))[:4]
    if not images:
        raise SystemExit("no images")

    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE),
            headless=False,
            viewport={"width": 1280, "height": 900},
            locale="zh-CN",
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(PUBLISH_URL, wait_until="domcontentloaded", timeout=90000)
        await asyncio.sleep(3)

        fi = page.locator('input[type="file"]').first
        await fi.set_input_files(str(images[0].resolve()))
        await asyncio.sleep(3)

        # dismiss cover modal
        for _ in range(5):
            modal = page.locator(".semi-modal-wrap")
            if await modal.count() == 0:
                break
            if "封面" in await modal.first.inner_text():
                for i in range(await page.locator(".semi-modal-wrap button").count()):
                    b = page.locator(".semi-modal-wrap button").nth(i)
                    if (await b.inner_text()).strip() == "保存":
                        await b.click()
                        break
            await asyncio.sleep(1)

        for extra in images[1:]:
            await page.locator('input[type="file"]').last.set_input_files(str(extra.resolve()))
            await asyncio.sleep(2)
            modal = page.locator(".semi-modal-wrap")
            if await modal.count() > 0 and "封面" in await modal.first.inner_text():
                for i in range(await page.locator(".semi-modal-wrap button").count()):
                    b = page.locator(".semi-modal-wrap button").nth(i)
                    if (await b.inner_text()).strip() == "保存":
                        await b.click()
                        break
            await asyncio.sleep(1)

        editor = page.locator('[contenteditable="true"]').first
        await editor.click()
        await page.keyboard.insert_text("BASI L1结业")
        await asyncio.sleep(1)

        await dump_page(page, "before_publish")

        # try expand 谁可以看
        for text in ("谁可以看", "公开", "所有人可见"):
            loc = page.get_by_text(text, exact=False)
            if await loc.count() > 0:
                try:
                    await loc.first.click(timeout=2000)
                    await asyncio.sleep(0.5)
                except Exception:
                    pass

        vis = page.get_by_text("仅自己可见", exact=True)
        n = await vis.count()
        print(f"仅自己可见 count: {n}")
        for i in range(n):
            try:
                await vis.nth(i).click(timeout=2000)
                print(f"clicked 仅自己可见 [{i}]")
                break
            except Exception as e:
                print(f"click fail [{i}]: {e}")

        await asyncio.sleep(1)
        await dump_page(page, "after_visibility")

        pub = page.locator("button").filter(has_text="发布")
        print("publish buttons count:", await pub.count())
        for i in range(await pub.count()):
            t = (await pub.nth(i).inner_text()).strip()
            print(f"  publish[{i}]: {t!r}")
        if await pub.count() > 0:
            await pub.last.click(force=True)
        await asyncio.sleep(6)
        await dump_page(page, "after_publish_click")

        await asyncio.sleep(3)
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
