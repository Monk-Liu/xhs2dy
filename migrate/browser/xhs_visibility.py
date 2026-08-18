"""小红书创作服务平台：批量修改笔记可见范围（仅自己可见 / 公开）。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from playwright.async_api import Page, async_playwright

from migrate.selectors_loader import get_list, get_selector

logger = logging.getLogger(__name__)

VisibilityMode = Literal["private", "public"]


@dataclass
class VisibilityChangeResult:
    mode: VisibilityMode
    dry_run: bool
    pages_visited: int = 0
    notes_seen: int = 0
    notes_changed: int = 0
    note_titles: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def visibility_label(mode: VisibilityMode) -> str:
    if mode == "public":
        return get_selector("xhs", "visibility", "permission_public") or "公开"
    return get_selector("xhs", "visibility", "permission_private") or "仅自己可见"


def note_manager_url(creator_url: str, note_manager_path: str) -> str:
    configured = get_selector("xhs", "visibility", "note_manager_url")
    if configured:
        return configured
    base = creator_url.rstrip("/")
    path = note_manager_path if note_manager_path.startswith("/") else f"/{note_manager_path}"
    return f"{base}{path}"


async def login_creator_interactive(
    profile_dir: Path,
    *,
    creator_url: str = "https://creator.xiaohongshu.com",
    headless: bool = False,
    timeout_seconds: int = 300,
) -> None:
    """打开创作服务平台并等待扫码/短信登录成功。"""
    profile_dir.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            viewport={"width": 1400, "height": 900},
            locale="zh-CN",
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(creator_url, wait_until="domcontentloaded", timeout=60000)
        logger.info("请在浏览器中登录小红书创作服务平台（扫码或短信），登录成功后自动继续")
        await _wait_creator_logged_in(page, timeout_seconds=timeout_seconds)
        await context.close()
    logger.info("创作平台登录态已保存到 %s", profile_dir)


async def batch_set_visibility(
    profile_dir: Path,
    *,
    mode: VisibilityMode,
    creator_url: str = "https://creator.xiaohongshu.com",
    note_manager_path: str = "/new/note-manager",
    headless: bool = False,
    dry_run: bool = True,
    max_notes: int = 0,
    page_delay_seconds: float = 2.0,
) -> VisibilityChangeResult:
    """在笔记管理页批量设置可见范围。

    dry_run=True 时只枚举当前列表中的笔记标题，不点击「批量修改权限」。
    """
    result = VisibilityChangeResult(mode=mode, dry_run=dry_run)
    label = visibility_label(mode)
    manager_url = note_manager_url(creator_url, note_manager_path)
    profile_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            viewport={"width": 1400, "height": 900},
            locale="zh-CN",
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            logger.info("打开笔记管理: %s", manager_url)
            await page.goto(manager_url, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(page_delay_seconds)
            await _ensure_creator_logged_in(page)

            while True:
                result.pages_visited += 1
                titles = await _list_note_titles(page)
                if not titles:
                    if result.pages_visited == 1:
                        result.errors.append(
                            "未在笔记管理页识别到笔记行。页面可能改版，请更新 "
                            "migrate/selectors/xhs.yaml 中 visibility 选择器。"
                        )
                    break

                for title in titles:
                    if max_notes > 0 and result.notes_seen >= max_notes:
                        break
                    result.notes_seen += 1
                    result.note_titles.append(title)

                if dry_run:
                    logger.info(
                        "dry-run 第 %d 页：发现 %d 条（累计 %d）",
                        result.pages_visited,
                        len(titles),
                        result.notes_seen,
                    )
                else:
                    changed = await _apply_visibility_on_page(page, label)
                    result.notes_changed += changed
                    logger.info(
                        "第 %d 页：已将可见范围设为「%s」（本页约 %d 条）",
                        result.pages_visited,
                        label,
                        changed,
                    )

                if max_notes > 0 and result.notes_seen >= max_notes:
                    break
                if not await _goto_next_page(page):
                    break
                await asyncio.sleep(page_delay_seconds)
        except Exception as exc:
            result.errors.append(str(exc))
            logger.exception("批量修改可见范围失败")
        finally:
            await context.close()

    return result


async def _wait_creator_logged_in(page: Page, *, timeout_seconds: int) -> None:
    logged_in = get_list("xhs", "visibility", "logged_in_markers") or [
        "笔记管理",
        "内容管理",
        "创作首页",
    ]
    login_markers = get_list("xhs", "visibility", "login_markers") or ["短信登录", "扫码登录"]
    for _ in range(max(1, timeout_seconds // 2)):
        body = await page.locator("body").inner_text()
        if any(m in body for m in logged_in) and not any(m in body for m in login_markers):
            logger.info("检测到创作服务平台已登录")
            return
        if "login" not in page.url and any(m in body for m in logged_in):
            logger.info("检测到创作服务平台已登录（URL=%s）", page.url)
            return
        await asyncio.sleep(2)
    raise TimeoutError(
        f"创作平台登录超时（{timeout_seconds}s），请执行: migrate login xhs-creator"
    )


async def _ensure_creator_logged_in(page: Page) -> None:
    body = await page.locator("body").inner_text()
    login_markers = get_list("xhs", "visibility", "login_markers") or ["短信登录", "扫码登录"]
    if "login" in page.url or any(m in body for m in login_markers):
        raise RuntimeError(
            "创作服务平台未登录。请先执行: migrate login xhs-creator"
        )


async def _list_note_titles(page: Page) -> list[str]:
    selectors = get_list("xhs", "visibility", "row_title_selectors") or [
        "table tbody tr",
    ]
    titles: list[str] = []
    for sel in selectors:
        rows = page.locator(sel)
        count = await rows.count()
        if count == 0:
            continue
        for i in range(count):
            text = (await rows.nth(i).inner_text()).strip()
            line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            if line and line not in ("全选", "操作"):
                titles.append(line[:80])
        if titles:
            break
    return titles


async def _click_first_matching_text(page: Page, texts: list[str]) -> bool:
    for text in texts:
        loc = page.get_by_text(text, exact=False)
        n = await loc.count()
        for i in range(n):
            item = loc.nth(i)
            try:
                if await item.is_visible():
                    await item.click(timeout=3000)
                    return True
            except Exception:
                continue
    return False


async def _apply_visibility_on_page(page: Page, label: str) -> int:
    """当前页：全选 → 批量修改权限 → 选择目标可见范围 → 确认。"""
    before = await _list_note_titles(page)
    select_all = get_list("xhs", "visibility", "select_all_texts") or ["全选"]
    batch = get_list("xhs", "visibility", "batch_permission_texts") or ["批量修改权限"]
    confirm = get_list("xhs", "visibility", "confirm_texts") or ["确定", "确认"]

    if not await _click_first_matching_text(page, select_all):
        # 尝试勾选表头 checkbox
        checkbox = page.locator("table thead input[type='checkbox'], .semi-checkbox").first
        if await checkbox.count() == 0:
            raise RuntimeError("未找到「全选」，请更新 selectors/xhs.yaml visibility.select_all_texts")
        await checkbox.click(timeout=5000)

    await asyncio.sleep(0.5)
    if not await _click_first_matching_text(page, batch):
        raise RuntimeError(
            "未找到「批量修改权限」，请更新 selectors/xhs.yaml visibility.batch_permission_texts"
        )

    await asyncio.sleep(0.8)
    target = page.get_by_text(label, exact=True)
    if await target.count() == 0:
        target = page.get_by_text(label, exact=False)
    if await target.count() == 0:
        raise RuntimeError(f"未找到可见范围选项「{label}」")
    await target.first.click(timeout=5000)

    await asyncio.sleep(0.5)
    if not await _click_first_matching_text(page, confirm):
        logger.warning("未点到确认按钮，若页面已自动保存可忽略")

    await asyncio.sleep(1.0)
    return len(before)


async def _goto_next_page(page: Page) -> bool:
    texts = get_list("xhs", "visibility", "next_page_texts") or ["下一页"]
    for text in texts:
        btn = page.get_by_role("button", name=text)
        if await btn.count() == 0:
            btn = page.get_by_text(text, exact=True)
        if await btn.count() == 0:
            continue
        item = btn.first
        try:
            disabled = await item.get_attribute("disabled")
            aria = await item.get_attribute("aria-disabled")
            if disabled is not None or aria == "true":
                return False
            cls = (await item.get_attribute("class")) or ""
            if "disabled" in cls:
                return False
            await item.click(timeout=3000)
            return True
        except Exception:
            continue
    return False
