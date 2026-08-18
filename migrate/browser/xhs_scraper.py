from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from playwright.async_api import BrowserContext, Page, Response, async_playwright

from migrate.models import MediaItem, NoteRecord, NoteType
from migrate.utils.cookies import parse_cookie_header
from migrate.utils.text import extract_tags
from migrate.utils.xhs_media import (
    _ensure_https,
    dedupe_image_urls,
    is_downloadable_xhs_image_url,
    normalize_xhs_image_url,
    pick_best_image_url,
    pick_display_cover_url,
)

logger = logging.getLogger(__name__)

USER_POSTED_API = "/api/sns/web/v1/user_posted"
NOTE_FEED_APIS = (
    "/api/sns/web/v1/feed",
    "/api/sns/web/v2/note",
    "/api/sns/web/v1/note",
    "/api/sns/web/v2/feed",
)


async def login_interactive(
    profile_dir: Path,
    *,
    start_url: str = "https://www.xiaohongshu.com",
    headless: bool = False,
    timeout_seconds: int = 300,
) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            viewport={"width": 1280, "height": 900},
            locale="zh-CN",
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(start_url)
        logger.info("请在浏览器中扫码登录小红书（登录成功后自动继续，无需按 Enter）")
        await _wait_xhs_login(page, context, timeout_seconds=timeout_seconds)
        await _save_cookies(context, profile_dir.parent / "xhs_cookies.json")
        await context.close()


async def _wait_xhs_login(page: Page, context: BrowserContext, *, timeout_seconds: int) -> None:
    for _ in range(timeout_seconds // 2):
        cookies = await context.cookies()
        if any(c["name"] == "web_session" and c["value"] for c in cookies):
            body = await page.locator("body").inner_text()
            if "手机号登录" not in body and "扫码" not in body[:200]:
                logger.info("检测到小红书登录成功")
                return
        await asyncio.sleep(2)
    raise TimeoutError(f"登录超时（{timeout_seconds}s），请重试 migrate login xhs")


async def _wait_enter() -> None:
    import sys

    if not sys.stdin.isatty():
        raise RuntimeError(
            "当前终端不支持交互输入，请使用自动检测登录或在本机终端执行 migrate login"
        )
    await asyncio.get_event_loop().run_in_executor(None, input, "按 Enter 继续… ")


async def _save_cookies(context: BrowserContext, path: Path) -> str:
    cookies = await context.cookies()
    cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(cookie_str, encoding="utf-8")
    return cookie_str


class XhsBrowserScraper:
    """通过 Playwright 拦截 user_posted / feed 接口抓取笔记。"""

    def __init__(
        self,
        profile_dir: Path,
        *,
        headless: bool = False,
        note_type_filter: str = "all",
        max_notes: int = 0,
        pick_order: str = "newest",
        preserve_original: bool = True,
        skip_note_ids: set[str] | None = None,
        note_delay_seconds: float = 5.0,
    ):
        self.profile_dir = profile_dir
        self.headless = headless
        self.note_type_filter = note_type_filter
        self.max_notes = max_notes
        self.pick_order = pick_order
        self.preserve_original = preserve_original
        self.skip_note_ids = skip_note_ids or set()
        self.note_delay_seconds = note_delay_seconds
        self._cookie_str = ""
        self._has_more = True
        self._got_user_posted = False

    async def scrape_profile(
        self, user_id: str, profile_url: str, *, cookie_str: str = ""
    ) -> list[NoteRecord]:
        summaries = await self._collect_summaries(user_id, profile_url, cookie_str=cookie_str)
        summaries = _select_summaries(summaries, self.max_notes, self.pick_order)
        summaries = [s for s in summaries if s["note_id"] not in self.skip_note_ids]
        logger.info("按 %s 选取 %d 条待抓取", self.pick_order, len(summaries))
        return await self._fetch_details(user_id, profile_url, summaries, cookie_str=cookie_str)

    async def scrape_sequential_resilient(
        self,
        user_id: str,
        profile_url: str,
        *,
        cookie_str: str = "",
    ) -> tuple[list[NoteRecord], list[dict[str, str]]]:
        """单浏览器会话：先扫主页再逐条打开详情，失败不中断。"""
        profile = profile_url or f"https://www.xiaohongshu.com/user/profile/{user_id}"
        summaries: list[dict[str, Any]] = []
        records: list[NoteRecord] = []
        failures: list[dict[str, str]] = []

        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await _apply_cookie_str(context, cookie_str)
            self._cookie_str = await _cookies_to_str(context)

            async def on_response(response: Response) -> None:
                if response.status != 200 or USER_POSTED_API not in response.url:
                    return
                try:
                    body = await response.json()
                except Exception:
                    return
                self._got_user_posted = True
                data = body.get("data") or {}
                if "has_more" in data:
                    self._has_more = bool(data.get("has_more"))
                for item in _parse_user_posted(body):
                    if not any(n["note_id"] == item["note_id"] for n in summaries):
                        summaries.append(item)

            page.on("response", on_response)
            logger.info("打开主页（单会话全量导出）: %s", profile)
            await page.goto(profile, wait_until="domcontentloaded", timeout=60000)
            await _wait_for_document_body(page)
            await asyncio.sleep(2)
            try:
                await _ensure_logged_in(page)
            except RuntimeError as exc:
                await context.close()
                raise RuntimeError(f"小红书未登录或触发风控: {exc}") from exc
            await _scroll_profile_for_full_notes(page)
            page.remove_listener("response", on_response)
            summaries = _merge_note_summaries(
                summaries, await _extract_summaries_from_initial_state(page)
            )

            ordered = _select_summaries(summaries, self.max_notes, self.pick_order)
            pending = [s for s in ordered if s["note_id"] not in self.skip_note_ids]
            logger.info(
                "全量导出：发现 %d 条，跳过 %d 条，待抓取 %d 条",
                len(ordered),
                len(ordered) - len(pending),
                len(pending),
            )

            for idx, summary in enumerate(pending, 1):
                note_id = summary["note_id"]
                title = summary.get("title", "")
                logger.info("抓取详情 [%d/%d] %s", idx, len(pending), note_id)
                try:
                    detail = await self._fetch_note_detail(page, summary)
                    if detail is None:
                        failures.append(
                            {
                                "note_id": note_id,
                                "title": title,
                                "error": "详情页抓取返回空（可能登录失效或笔记不可见）",
                                "phase": "scrape",
                            }
                        )
                        continue
                    if not _match_note_type(detail.note_type, self.note_type_filter):
                        failures.append(
                            {
                                "note_id": note_id,
                                "title": title,
                                "error": f"笔记类型 {detail.note_type.value} 被过滤器排除",
                                "phase": "filter",
                            }
                        )
                        continue
                    records.append(detail)
                except Exception as exc:
                    failures.append(
                        {
                            "note_id": note_id,
                            "title": title,
                            "error": str(exc),
                            "phase": "scrape",
                        }
                    )
                if idx < len(pending) and self.note_delay_seconds > 0:
                    await asyncio.sleep(self.note_delay_seconds)
            await context.close()

        return records, failures

    async def scrape_batch(
        self,
        user_id: str,
        profile_url: str,
        *,
        limit: int,
        cookie_str: str = "",
    ) -> list[NoteRecord]:
        """按时间顺序增量导出：跳过 skip_note_ids，最多抓取 limit 条。"""
        summaries = await self._collect_summaries(user_id, profile_url, cookie_str=cookie_str)
        ordered = _select_summaries(summaries, 0, self.pick_order)
        pending = [s for s in ordered if s["note_id"] not in self.skip_note_ids]
        if limit > 0:
            pending = pending[:limit]
        logger.info(
            "增量导出：共 %d 条，跳过 %d 条，本批抓取 %d 条",
            len(ordered),
            len(ordered) - len(pending) if limit <= 0 else len(self.skip_note_ids),
            len(pending),
        )
        return await self._fetch_details(user_id, profile_url, pending, cookie_str=cookie_str)

    async def _collect_summaries(
        self, user_id: str, profile_url: str, *, cookie_str: str = ""
    ) -> list[dict[str, Any]]:
        url = profile_url or f"https://www.xiaohongshu.com/user/profile/{user_id}"
        summaries: list[dict[str, Any]] = []

        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await _apply_cookie_str(context, cookie_str)
            self._cookie_str = await _cookies_to_str(context)

            async def on_response(response: Response) -> None:
                if response.status != 200 or USER_POSTED_API not in response.url:
                    return
                try:
                    body = await response.json()
                except Exception:
                    return
                self._got_user_posted = True
                data = body.get("data") or {}
                if "has_more" in data:
                    self._has_more = bool(data.get("has_more"))
                notes = _parse_user_posted(body)
                for item in notes:
                    if not any(n["note_id"] == item["note_id"] for n in summaries):
                        summaries.append(item)

            page.on("response", on_response)
            logger.info("打开主页: %s", url)
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(2)
            await _ensure_logged_in(page)
            await _scroll_profile_for_full_notes(page)
            page.remove_listener("response", on_response)
            summaries = _merge_note_summaries(
                summaries, await _extract_summaries_from_initial_state(page)
            )
            await context.close()

        logger.info("共发现 %d 条笔记摘要", len(summaries))
        return summaries

    async def _fetch_details(
        self,
        user_id: str,
        profile_url: str,
        summaries: list[dict[str, Any]],
        *,
        cookie_str: str = "",
    ) -> list[NoteRecord]:
        records: list[NoteRecord] = []
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await _apply_cookie_str(context, cookie_str)
            self._cookie_str = await _cookies_to_str(context)

            for idx, summary in enumerate(summaries, 1):
                note_id = summary["note_id"]
                logger.info("抓取详情 [%d/%d] %s", idx, len(summaries), note_id)
                detail = await self._fetch_note_detail(page, summary)
                if detail is None:
                    continue
                if not _match_note_type(detail.note_type, self.note_type_filter):
                    continue
                records.append(detail)
                if idx < len(summaries) and self.note_delay_seconds > 0:
                    await asyncio.sleep(self.note_delay_seconds)
            await context.close()
        return records

    async def refetch_one(
        self,
        note_id: str,
        user_id: str,
        profile_url: str,
        *,
        cookie_str: str = "",
        hint: dict[str, Any] | None = None,
    ) -> NoteRecord | None:
        """重新抓取单条笔记（用于补全封面/正文后重发）。"""
        url = profile_url or f"https://www.xiaohongshu.com/user/profile/{user_id}"
        summaries: list[dict[str, Any]] = []
        hint_url = (hint or {}).get("source_url", "")
        skip_profile_scan = bool(hint_url and note_id in hint_url)

        if not skip_profile_scan:
            async with async_playwright() as p:
                context = await p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=self.headless,
                    viewport={"width": 1280, "height": 900},
                    locale="zh-CN",
                )
                page = context.pages[0] if context.pages else await context.new_page()
                await _apply_cookie_str(context, cookie_str)
                self._cookie_str = await _cookies_to_str(context)

                async def on_response(response: Response) -> None:
                    if response.status != 200 or USER_POSTED_API not in response.url:
                        return
                    try:
                        body = await response.json()
                    except Exception:
                        return
                    for item in _parse_user_posted(body):
                        if not any(s["note_id"] == item["note_id"] for s in summaries):
                            summaries.append(item)

                page.on("response", on_response)
                await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(2)
                await _scroll_profile_for_full_notes(page)
                summaries = _merge_note_summaries(
                    summaries, await _extract_summaries_from_initial_state(page)
                )
                await context.close()

        summary = next((s for s in summaries if s["note_id"] == note_id), None)
        if summary is None and hint:
            summary = {
                "note_id": note_id,
                "title": hint.get("title", ""),
                "desc": hint.get("content", ""),
                "type": hint.get("note_type", "normal"),
                "xsec_token": _xsec_token_from_url(hint.get("source_url", "")),
                "image_list": [],
                "video": None,
            }
        if summary is None:
            logger.error("未找到笔记摘要: %s", note_id)
            return None

        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await _apply_cookie_str(context, cookie_str)
            self._cookie_str = await _cookies_to_str(context)
            detail = await self._fetch_note_detail(page, summary)
            await context.close()
        return detail

    @property
    def cookie_str(self) -> str:
        return self._cookie_str

    async def _fetch_note_detail(self, page: Page, summary: dict[str, Any]) -> NoteRecord | None:
        note_id = summary["note_id"]
        xsec_token = summary.get("xsec_token", "")
        params = {"xsec_token": xsec_token, "xsec_source": "pc_user"} if xsec_token else {}
        query = f"?{urlencode(params)}" if params else ""
        note_url = f"https://www.xiaohongshu.com/explore/{note_id}{query}"

        captured: dict[str, Any] | None = None
        network_video_urls: list[str] = []
        network_image_urls: list[str] = []

        async def on_response(response: Response) -> None:
            nonlocal captured
            url = response.url
            if response.status in (200, 206) and _is_xhs_video_cdn_url(url):
                network_video_urls.append(url)
            if response.status == 200 and is_downloadable_xhs_image_url(url):
                network_image_urls.append(url)
            if response.status != 200:
                return
            if not any(api in url for api in NOTE_FEED_APIS):
                return
            try:
                body = await response.json()
            except Exception:
                return
            card = _extract_note_card(body)
            if card and card.get("note_id") == note_id:
                captured = card

        page.on("response", on_response)
        try:
            await page.goto(note_url, wait_until="domcontentloaded", timeout=60000)
            is_video_note = (summary.get("type") or "").lower() == "video"
            if is_video_note:
                await _prime_video_playback(page)
                await asyncio.sleep(2)
            else:
                await asyncio.sleep(2.5)
            if not is_video_note:
                await _prime_image_carousel(page)
        except Exception as exc:
            logger.warning("打开笔记失败 %s: %s", note_id, exc)
            return None
        finally:
            page.remove_listener("response", on_response)

        if not captured:
            captured = {
                "note_id": note_id,
                "title": summary.get("title", ""),
                "desc": summary.get("desc", ""),
                "type": summary.get("type", "normal"),
                "image_list": summary.get("image_list", []),
                "video": summary.get("video"),
            }

        if not _has_media(captured):
            dom_images = dedupe_image_urls(await _extract_images_from_dom(page))
            if not dom_images:
                dom_images = dedupe_image_urls(network_image_urls)
            if dom_images:
                captured["image_list"] = [{"url_default": url} for url in dom_images]
        elif captured.get("type", "normal") != "video":
            if not _has_downloadable_images(captured):
                ordered = await _extract_ordered_images_from_initial_state(page, note_id)
                if ordered:
                    captured["image_list"] = [{"url_default": url} for url in ordered]
                    logger.info("从 __INITIAL_STATE__ 获取 %d 张图片（含 pre_post）", len(ordered))
                else:
                    dom_images = dedupe_image_urls(await _extract_images_from_dom(page))
                    if not dom_images:
                        dom_images = dedupe_image_urls(
                            await _extract_images_from_initial_state(page, note_id)
                        )
                    if not dom_images:
                        dom_images = dedupe_image_urls(network_image_urls)
                        api_count = len(
                            captured.get("image_list") or summary.get("image_list") or []
                        )
                        if api_count > 0 and len(dom_images) > api_count:
                            dom_images = dom_images[:api_count]
                        elif len(dom_images) > 9:
                            dom_images = dom_images[:9]
                    if not dom_images:
                        profile_img = pick_display_cover_url(summary)
                        if profile_img:
                            dom_images = [profile_img]
                    if dom_images:
                        captured["image_list"] = [{"url_default": url} for url in dom_images]
                        logger.info("从页面/网络获取 %d 张图片", len(dom_images))
            else:
                api_list = captured.get("image_list") or []
                ordered = await _extract_ordered_images_from_initial_state(page, note_id)
                if ordered and len(ordered) >= max(len(api_list), 1):
                    captured["image_list"] = [{"url_default": url} for url in ordered]
                    logger.info("使用 __INITIAL_STATE__ 图片顺序 (%d 张)", len(ordered))
                elif len(api_list) >= 1:
                    logger.debug("保留 API image_list 顺序 (%d 张)", len(api_list))
                else:
                    dom_images = dedupe_image_urls(await _extract_images_from_dom(page))
                    if not dom_images:
                        dom_images = dedupe_image_urls(
                            await _extract_images_from_initial_state(page, note_id)
                        )
                    if dom_images:
                        captured["image_list"] = [{"url_default": url} for url in dom_images]

        is_video = (captured.get("type") or "").lower() == "video" or summary.get("type") == "video"
        if is_video and not _pick_video_url(captured.get("video") or {}):
            dom_video = await _extract_video_from_dom(page)
            if dom_video:
                captured["video"] = {"url": dom_video}
                logger.info("从 DOM 获取视频 URL")
            elif network_video_urls:
                best = _pick_best_network_video_url(network_video_urls)
                if best:
                    captured["video"] = {"url": best}
                    logger.info("从网络请求获取视频 URL")

        if is_video:
            # 主页列表 cover 最可靠；详情页/DOM 易混入评论区图片
            profile_cover = pick_display_cover_url({"cover": summary.get("cover") or {}})
            cover_url = (
                profile_cover
                or pick_display_cover_url(summary)
                or pick_display_cover_url(captured)
                or await _extract_cover_from_initial_state(page, note_id)
            )
            if not cover_url:
                poster = await _extract_video_poster_from_dom(page)
                if poster and "blob:" not in poster and is_downloadable_xhs_image_url(poster):
                    cover_url = poster
            if not cover_url:
                dom_images = dedupe_image_urls(await _extract_video_cover_images_from_dom(page))
                if dom_images:
                    cover_url = dom_images[0]
            if cover_url:
                captured["cover"] = {"url_default": _ensure_https(cover_url)}
                captured["image_list"] = [{"url_default": _ensure_https(cover_url)}]
                logger.info("已获取视频展示封面 URL: %s", cover_url.split("/")[-1][:48])
            else:
                logger.warning("未能获取视频展示封面，将回退到视频截帧: %s", note_id)

        if not (captured.get("desc") or captured.get("description") or "").strip():
            dom_desc = await _extract_desc_from_dom(page)
            if dom_desc:
                captured["desc"] = dom_desc

        return _card_to_record(captured, note_url, prefer_original=self.preserve_original)


async def _cookies_to_str(context: BrowserContext) -> str:
    cookies = await context.cookies()
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies)


async def _profile_has_xhs_session(context: BrowserContext) -> bool:
    cookies = await context.cookies()
    return any(c.get("name") == "web_session" and c.get("value") for c in cookies)


async def _apply_cookie_str(context: BrowserContext, cookie_str: str) -> None:
    """仅在 profile 尚无有效 web_session 时注入 cookie 文件。

    否则会用过期的 secrets/xhs_cookie.txt 覆盖 persistent profile 里的有效登录态，
    表现为「每次运行都要重新扫码」。
    """
    if not cookie_str.strip():
        return
    if await _profile_has_xhs_session(context):
        logger.info("已复用 browser profile 登录态，跳过注入 cookie 文件")
        return
    await context.add_cookies(parse_cookie_header(cookie_str))
    logger.info("profile 无有效 session，已从 cookie 文件注入登录态")


async def _ensure_logged_in(page: Page) -> None:
    body = await page.locator("body").inner_text()
    if "安全限制" in body or "IP存在风险" in body:
        raise RuntimeError(
            "小红书触发 IP 安全限制。请切换网络（如手机热点）后重试，"
            "或在本机浏览器登录后执行 migrate login xhs"
        )
    if "扫码" in body and "登录" in body and "user/profile" in page.url:
        raise RuntimeError(
            "小红书未登录。请先执行: migrate login xhs ，扫码登录后再运行 migrate run"
        )


async def _wait_for_document_body(page: Page, *, timeout_ms: int = 30000) -> None:
    """等待 document.body 可用，避免 SPA 首屏未挂载时 scrollHeight 报错。"""
    await page.wait_for_function(
        "() => !!(document.body || document.documentElement)",
        timeout=timeout_ms,
    )


async def _scroll_to_page_bottom(page: Page) -> None:
    await _wait_for_document_body(page)
    await page.evaluate(
        """() => {
          const root = document.scrollingElement || document.documentElement || document.body;
          if (root) window.scrollTo(0, root.scrollHeight);
        }"""
    )


async def _scroll_profile(page: Page, should_continue, *, max_rounds: int = 80) -> None:
    stale_rounds = 0
    last_count = 0

    for _ in range(max_rounds):
        if not should_continue():
            logger.info("API 指示已无更多笔记，停止滚动")
            break

        await _scroll_to_page_bottom(page)
        await asyncio.sleep(1.8)

        count = await page.locator('section.note-item, a[href*="/explore/"]').count()
        if count <= last_count:
            stale_rounds += 1
        else:
            stale_rounds = 0
        last_count = count

        if stale_rounds >= 3:
            break


async def _scroll_profile_for_full_notes(page: Page, *, max_rounds: int = 80) -> None:
    """滚动主页直到前端缓存的笔记列表稳定（不依赖 user_posted 的 has_more）。"""
    stale_rounds = 0
    last_count = 0
    await _wait_for_document_body(page)

    for _ in range(max_rounds):
        count = await _count_profile_notes_in_state(page)
        if count <= last_count:
            stale_rounds += 1
        else:
            stale_rounds = 0
        last_count = count

        if stale_rounds >= 3 and last_count > 0:
            logger.info("主页笔记列表已稳定（%d 条），停止滚动", last_count)
            break

        await _scroll_to_page_bottom(page)
        await asyncio.sleep(1.8)


async def _count_profile_notes_in_state(page: Page) -> int:
    count = await page.evaluate(
        """() => {
          const unwrap = (v) => (v && v.__v_isRef ? v._value ?? v._rawValue : v);
          const notes = unwrap(window.__INITIAL_STATE__?.user?.notes);
          const ids = new Set();
          const walk = (node) => {
            if (!node) return;
            if (Array.isArray(node)) { node.forEach(walk); return; }
            if (typeof node !== 'object') return;
            const id = node.noteId || node.note_id || node.id;
            if (id && (node.displayTitle !== undefined || node.title !== undefined || node.type || node.cover)) {
              ids.add(String(id));
              return;
            }
            for (const v of Object.values(node)) walk(v);
          };
          walk(notes);
          return ids.size;
        }"""
    )
    return int(count or 0)


async def _extract_summaries_from_initial_state(page: Page) -> list[dict[str, Any]]:
    """从主页 __INITIAL_STATE__ 读取完整笔记列表（比 user_posted API 更全）。"""
    raw = await page.evaluate(
        """() => {
          const unwrap = (v) => (v && v.__v_isRef ? v._value ?? v._rawValue : v);
          const notes = unwrap(window.__INITIAL_STATE__?.user?.notes);
          const flat = [];
          const walk = (node) => {
            if (!node) return;
            if (Array.isArray(node)) { node.forEach(walk); return; }
            if (typeof node !== 'object') return;
            const id = node.noteId || node.note_id || node.id;
            if (id && (node.displayTitle !== undefined || node.title !== undefined || node.type || node.cover)) {
              flat.push(node);
              return;
            }
            for (const v of Object.values(node)) walk(v);
          };
          walk(notes);
          return flat;
        }"""
    )
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        summary = _parse_state_note(item)
        if summary and summary["note_id"] not in seen:
            seen.add(summary["note_id"])
            results.append(summary)
    if results:
        logger.info("从 __INITIAL_STATE__ 读取 %d 条笔记摘要", len(results))
    return results


def _parse_state_note(item: dict[str, Any]) -> dict[str, Any] | None:
    note_id = item.get("noteId") or item.get("note_id") or item.get("id")
    if not note_id:
        return None
    cover = item.get("cover") or {}
    if not isinstance(cover, dict):
        cover = {}
    image_list = item.get("imageList") or item.get("image_list") or []
    if not image_list and cover:
        image_list = [cover]
    published_at = _parse_time(
        item.get("time") or item.get("createTime") or item.get("lastUpdateTime")
    )
    return {
        "note_id": str(note_id),
        "title": item.get("displayTitle") or item.get("title") or "",
        "desc": item.get("desc") or item.get("description") or "",
        "type": item.get("type") or "normal",
        "xsec_token": item.get("xsecToken") or item.get("xsec_token") or "",
        "cover": cover,
        "image_list": image_list,
        "video": item.get("video"),
        "published_at": published_at,
    }


def _merge_note_summaries(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """合并多来源摘要：API 优先，用其它来源补全缺失字段与漏掉的 note_id。"""
    by_id: dict[str, dict[str, Any]] = {}

    for group in groups:
        for item in group:
            note_id = item.get("note_id")
            if not note_id:
                continue
            if note_id not in by_id:
                by_id[note_id] = dict(item)
                continue
            prev = by_id[note_id]
            merged = dict(prev)
            for key, value in item.items():
                if key == "image_list":
                    if value and not merged.get("image_list"):
                        merged["image_list"] = value
                elif key == "video":
                    if value and not merged.get("video"):
                        merged["video"] = value
                elif key == "cover":
                    if value and not merged.get("cover"):
                        merged["cover"] = value
                elif value and not merged.get(key):
                    merged[key] = value
            by_id[note_id] = merged

    return list(by_id.values())


def _parse_user_posted(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get("data") or {}
    raw_notes = data.get("notes") or data.get("note_list") or []
    results: list[dict[str, Any]] = []

    for item in raw_notes:
        if not isinstance(item, dict):
            continue
        note_id = item.get("note_id") or item.get("id")
        if not note_id:
            continue
        note_type = item.get("type") or "normal"
        published_at = _parse_time(
            item.get("time") or item.get("last_update_time") or item.get("create_time")
        )
        image_list = item.get("image_list") or item.get("images_list") or []
        cover = item.get("cover") or item.get("cover_image") or {}
        if not image_list and cover:
            image_list = [cover]
        results.append(
            {
                "note_id": str(note_id),
                "title": item.get("display_title") or item.get("title") or "",
                "desc": item.get("desc") or "",
                "type": note_type,
                "xsec_token": item.get("xsec_token") or "",
                "cover": cover if isinstance(cover, dict) else {},
                "image_list": image_list,
                "video": item.get("video"),
                "published_at": published_at,
            }
        )
    return results


def _extract_note_card(body: dict[str, Any]) -> dict[str, Any] | None:
    data = body.get("data") or {}
    items = data.get("items") or []
    for item in items:
        card = item.get("note_card") or item.get("note") or item
        if isinstance(card, dict) and card.get("note_id"):
            return card
    if data.get("note_id"):
        return data
    return None


def _card_to_record(
    card: dict[str, Any], source_url: str, *, prefer_original: bool = False
) -> NoteRecord:
    note_id = str(card.get("note_id", ""))
    raw_type = (card.get("type") or "normal").lower()
    note_type = NoteType.VIDEO if raw_type == "video" else NoteType.IMAGE

    title = (card.get("title") or "").strip()
    desc = (card.get("desc") or card.get("description") or "").strip()
    tags = extract_tags(desc)
    if card.get("tag_list"):
        for tag in card["tag_list"]:
            name = tag.get("name") if isinstance(tag, dict) else str(tag)
            if name and name not in tags:
                tags.append(name.lstrip("#"))

    media = _extract_media(card, note_type, prefer_original=prefer_original)
    published_at = _parse_time(card.get("time") or card.get("last_update_time"))

    return NoteRecord(
        note_id=note_id,
        source_url=source_url,
        note_type=note_type,
        title=title,
        content=desc,
        tags=tags,
        media=media,
        published_at=published_at,
    )


def _extract_media(
    card: dict[str, Any], note_type: NoteType, *, prefer_original: bool = False
) -> list[MediaItem]:
    media: list[MediaItem] = []

    if note_type == NoteType.VIDEO:
        video = card.get("video") or {}
        url = _pick_video_url(video)
        if url:
            cover = pick_display_cover_url(card)
            if cover:
                media.append(MediaItem(url=cover, kind="cover"))
            media.append(MediaItem(url=url, kind="video"))
        return media

    for img in card.get("image_list") or []:
        img_dict = img if isinstance(img, dict) else {"url_default": img}
        url = pick_best_image_url(img_dict, prefer_original=prefer_original)
        if not url:
            for key in ("url_default", "urlDefault", "url", "original"):
                raw = img_dict.get(key)
                if isinstance(raw, str) and raw:
                    url = normalize_xhs_image_url(_ensure_https(raw))
                    break
            if not url:
                for info in img_dict.get("info_list") or img_dict.get("infoList") or []:
                    if isinstance(info, dict) and info.get("url"):
                        url = normalize_xhs_image_url(_ensure_https(info["url"]))
                        break
        allow_pre = "notes_pre_post" in (url or "").lower()
        allow_spec = "spectrum/" in (url or "").lower()
        if url and is_downloadable_xhs_image_url(
            url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
        ):
            media.append(MediaItem(url=url, kind="image"))
    return media


def _pick_image_url(img: dict[str, Any], *, prefer_original: bool = False) -> str:
    return pick_best_image_url(img, prefer_original=prefer_original)


def _pick_video_url(video: dict[str, Any]) -> str:
    media = video.get("media") or {}
    stream = media.get("stream") or {}
    for codec in ("h264", "h265", "av1"):
        entries = stream.get(codec) or []
        if entries and isinstance(entries[0], dict):
            url = entries[0].get("master_url") or entries[0].get("backup_url")
            if url:
                return url
    consumer = video.get("consumer") or {}
    key = consumer.get("origin_video_key")
    if key and isinstance(key, str):
        if key.startswith("http"):
            return key
        normalized = key.lstrip("/")
        if normalized.endswith(".mp4") or "/stream/" in normalized:
            return f"https://sns-video-bd.xhscdn.com/{normalized}"
    return video.get("url") or ""


def _is_xhs_video_cdn_url(url: str) -> bool:
    lower = url.lower()
    if "xhscdn.com" not in lower:
        return False
    return ".mp4" in lower or ".m3u8" in lower or "/stream/" in lower


def _pick_best_network_video_url(urls: list[str]) -> str:
    if not urls:
        return ""
    by_path: dict[str, str] = {}
    for url in urls:
        path = url.split("?", 1)[0]
        prev = by_path.get(path)
        if not prev or len(url) > len(prev):
            by_path[path] = url
    candidates = list(by_path.values())
    mp4 = [u for u in candidates if ".mp4" in u.lower()]
    return mp4[0] if mp4 else candidates[0]


async def _prime_video_playback(page: Page) -> None:
    """尝试触发视频加载，以便拦截 CDN mp4 请求。"""
    try:
        video = page.locator("video").first
        if await video.count() == 0:
            return
        await video.wait_for(state="attached", timeout=8000)
        await video.scroll_into_view_if_needed(timeout=5000)
        await video.click(timeout=5000)
    except Exception:
        pass


def _xsec_token_from_url(source_url: str) -> str:
    from urllib.parse import parse_qs, urlparse

    if not source_url:
        return ""
    return parse_qs(urlparse(source_url).query).get("xsec_token", [""])[0]


def _pick_cover(card: dict[str, Any], *, prefer_original: bool = False) -> str:
    return pick_display_cover_url(card)


async def _extract_cover_from_initial_state(page: Page, note_id: str) -> str:
    """从页面内嵌 __INITIAL_STATE__ 读取展示封面（视频笔记的 imageList）。"""
    raw = await page.evaluate(
        """(noteId) => {
          const state = window.__INITIAL_STATE__;
          const map = state?.note?.noteDetailMap;
          if (!map) return null;
          const entry = map[noteId] || Object.values(map)[0];
          const note = entry?.note || entry;
          if (!note) return null;
          return {
            cover: note.cover,
            imageList: note.imageList,
            image_list: note.image_list,
            video: note.video ? { cover: note.video.cover, image: note.video.image } : null,
          };
        }""",
        note_id,
    )
    if not raw:
        return ""
    return pick_display_cover_url(raw)


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        ts = value / 1000 if value > 1e12 else value
        return datetime.fromtimestamp(ts)
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                continue
    return None


def _has_downloadable_images(card: dict[str, Any]) -> bool:
    for img in card.get("image_list") or []:
        url = pick_best_image_url(img if isinstance(img, dict) else {"url_default": img})
        if is_downloadable_xhs_image_url(url):
            return True
    cover = card.get("cover") or {}
    if isinstance(cover, dict):
        url = pick_display_cover_url({"cover": cover})
        if is_downloadable_xhs_image_url(url):
            return True
    return False


def _has_media(card: dict[str, Any]) -> bool:
    if _pick_video_url(card.get("video") or {}):
        return True
    for img in card.get("image_list") or []:
        url = _pick_image_url(img if isinstance(img, dict) else {"url_default": img})
        if url and "/comment/" not in url:
            return True
    return False


async def _screenshot_video_cover(page: Page, note_id: str, cache_root: Path) -> str:
    """从笔记页视频播放器截图作为封面（无独立封面图时的兜底）。"""
    out_dir = cache_root / "cover_cache" / note_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "cover.png"
    try:
        video = page.locator("video").first
        if await video.count() == 0:
            return ""
        await video.wait_for(state="visible", timeout=10000)
        await asyncio.sleep(1.5)
        await video.screenshot(path=str(out))
        if out.exists() and out.stat().st_size > 1024:
            return str(out.resolve())
    except Exception as exc:
        logger.debug("视频封面截图失败: %s", exc)
    return ""


async def _extract_video_poster_from_dom(page: Page) -> str:
    poster = await page.evaluate(
        """() => {
          const v = document.querySelector('video');
          if (v && v.poster) return v.poster;
          return '';
        }"""
    )
    return _ensure_https((poster or "").strip())


async def _extract_video_cover_images_from_dom(page: Page) -> list[str]:
    """优先取笔记播放器区域的大图作为视频封面。"""
    urls = await page.evaluate(
        """() => {
          const root = document.querySelector('[class*="player"], [class*="video"], .note-content, #detail-desc')?.closest('section')
            || document.querySelector('main') || document.body;
          return [...root.querySelectorAll('img[src*="sns-webpic"], img[src*="spectrum"]')]
            .filter(img => img.naturalWidth >= 240)
            .filter(img => !img.src.includes('/comment/') && !img.src.includes('notes_pre_post'))
            .sort((a,b) => (b.naturalWidth*b.naturalHeight) - (a.naturalWidth*a.naturalHeight))
            .map(img => img.src);
        }"""
    )
    return dedupe_image_urls([normalize_xhs_image_url(_ensure_https(u)) for u in urls if u])


async def _extract_video_from_dom(page: Page) -> str:
    """从笔记详情页 DOM / 内嵌 state 提取视频地址。"""
    url = await page.evaluate(
        """() => {
          const v = document.querySelector('video');
          if (v) {
            if (v.src && v.src.startsWith('http')) return v.src;
            const s = v.querySelector('source');
            if (s && s.src && s.src.startsWith('http')) return s.src;
          }
          const state = window.__INITIAL_STATE__;
          if (state && state.note && state.note.noteDetailMap) {
            const map = state.note.noteDetailMap;
            for (const id of Object.keys(map)) {
              const note = map[id]?.note || map[id];
              const video = note?.video;
              if (!video) continue;
              const consumer = video.consumer || {};
              if (consumer.origin_video_key && consumer.origin_video_key.startsWith('http'))
                return consumer.origin_video_key;
              const media = video.media || {};
              const stream = media.stream || {};
              for (const codec of ['h264', 'h265']) {
                const entries = stream[codec] || [];
                if (entries[0]?.master_url) return entries[0].master_url;
                if (entries[0]?.backup_url) return entries[0].backup_url;
              }
            }
          }
          return '';
        }"""
    )
    return (url or "").strip()


async def _prime_image_carousel(page: Page) -> None:
    """图文笔记：等待轮播图加载并切换以触发高清图。"""
    try:
        await page.wait_for_selector('img[src*="sns-webpic"], img[src*="sns-img"]', timeout=8000)
    except Exception:
        pass
    for sel in (
        '[class*="swiper"] button[class*="next"]',
        '[class*="carousel"] [class*="next"]',
        ".arrow-controller.right",
    ):
        try:
            btn = page.locator(sel).first
            if await btn.count() > 0:
                for _ in range(3):
                    await btn.click(timeout=2000)
                    await asyncio.sleep(0.8)
                break
        except Exception:
            continue


async def _extract_ordered_images_from_initial_state(page: Page, note_id: str) -> list[str]:
    """从 __INITIAL_STATE__ 按 imageList 顺序读取每张图的一个高清 URL。"""
    raw = await page.evaluate(
        """(noteId) => {
          const map = window.__INITIAL_STATE__?.note?.noteDetailMap;
          const note = map?.[noteId]?.note;
          if (!note) return [];
          const list = note.imageList || note.image_list || [];
          const urls = [];
          for (const img of list) {
            if (!img) continue;
            let url = '';
            const infos = img.infoList || img.info_list || [];
            for (const info of infos) {
              const scene = (info.image_scene || info.imageScene || '').toUpperCase();
              if (scene === 'WB_DFT' && info.url) { url = info.url; break; }
            }
            if (!url) {
              for (const key of ['urlDefault', 'url_default', 'url', 'original']) {
                if (img[key]) { url = img[key]; break; }
              }
            }
            if (url) urls.push(url);
          }
          return urls;
        }""",
        note_id,
    )
    ordered: list[str] = []
    for url in raw:
        if not url:
            continue
        normalized = normalize_xhs_image_url(_ensure_https(url))
        if is_downloadable_xhs_image_url(
            normalized, allow_notes_pre_post=True, allow_spectrum=True
        ):
            ordered.append(normalized)
    return ordered


async def _extract_images_from_initial_state(page: Page, note_id: str) -> list[str]:
    """从 __INITIAL_STATE__ 读取图文笔记 imageList。"""
    raw = await page.evaluate(
        """(noteId) => {
          const state = window.__INITIAL_STATE__;
          const map = state?.note?.noteDetailMap;
          if (!map) return [];
          const entry = map[noteId] || Object.values(map)[0];
          const note = entry?.note || entry;
          if (!note) return [];
          const list = note.imageList || note.image_list || [];
          const urls = [];
          for (const img of list) {
            if (!img) continue;
            for (const key of ['urlDefault', 'url_default', 'url', 'original', 'urlPre', 'url_pre']) {
              if (img[key]) urls.push(img[key]);
            }
            for (const info of (img.infoList || img.info_list || [])) {
              if (info?.url) urls.push(info.url);
            }
          }
          return urls;
        }""",
        note_id,
    )
    return [_ensure_https(u) for u in raw if u]


async def _extract_images_from_dom(page: Page) -> list[str]:
    await asyncio.sleep(1.5)
    urls = await page.eval_on_selector_all(
        'img[src*="sns-webpic"], img[src*="sns-img"]',
        """els => els.map(e => e.src).filter(src =>
            src && !src.includes('avatar') && !src.includes('/w/120/')
            && !src.includes('/comment/') && !src.includes('notes_pre_post')
        )""",
    )
    return dedupe_image_urls([normalize_xhs_image_url(u) for u in urls if u])


async def _extract_desc_from_dom(page: Page) -> str:
    """API 未返回 desc 时，从笔记详情页 DOM 提取正文。"""
    selectors = (
        "#detail-desc",
        "#detail-desc .note-text",
        '[class*="note-content"]',
        '[class*="desc"]',
        ".note-text",
    )
    for sel in selectors:
        loc = page.locator(sel).first
        if await loc.count() == 0:
            continue
        try:
            text = (await loc.inner_text(timeout=3000)).strip()
        except Exception:
            continue
        if text and len(text) > 1:
            return text

    try:
        meta = page.locator('meta[name="description"]').first
        if await meta.count() > 0:
            content = await meta.get_attribute("content")
            if content and content.strip():
                return content.strip()
    except Exception:
        pass
    return ""


def _match_note_type(note_type: NoteType, filter_type: str) -> bool:
    if filter_type == "all":
        return True
    if filter_type == "video":
        return note_type == NoteType.VIDEO
    if filter_type == "image":
        return note_type == NoteType.IMAGE
    return True


def _select_summaries(
    summaries: list[dict[str, Any]],
    max_notes: int,
    pick_order: str,
) -> list[dict[str, Any]]:
    if not summaries:
        return []

    with_time = [s for s in summaries if s.get("published_at")]
    if with_time:
        pool = sorted(
            with_time,
            key=lambda s: s["published_at"],
            reverse=(pick_order != "oldest"),
        )
    elif pick_order == "oldest":
        # 滚动到底后，后加载的摘要通常在列表末尾，对应更早的笔记
        pool = list(reversed(summaries))
    else:
        pool = list(summaries)

    if max_notes > 0:
        return pool[:max_notes]
    return pool
