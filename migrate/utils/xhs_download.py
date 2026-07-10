from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx

from migrate.utils.xhs_media import cover_download_variants, is_downloadable_xhs_image_url

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.xiaohongshu.com/",
    "Origin": "https://www.xiaohongshu.com",
}


def _url_download_flags(url: str) -> tuple[bool, bool]:
    lower = url.lower()
    return "notes_pre_post" in lower, "spectrum/" in lower


def _image_file_id(url: str) -> str:
    return url.split("!")[0].rsplit("/", 1)[-1]


def download_xhs_image(
    url: str,
    target: Path,
    *,
    cookie: str = "",
    timeout: float = 120.0,
    profile_dir: Path | None = None,
    referer_url: str = "",
) -> bool:
    """下载小红书 CDN 图片，httpx 失败时用 Playwright 浏览器会话兜底。"""
    allow_pre, allow_spec = _url_download_flags(url)
    if not is_downloadable_xhs_image_url(
        url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
    ):
        logger.warning("跳过不可下载的图片 URL: %s", url[:96])
        return False

    referer = referer_url or DEFAULT_HEADERS["Referer"]
    headers = {**DEFAULT_HEADERS, "Referer": referer}
    if cookie:
        headers["Cookie"] = cookie

    for candidate in cover_download_variants(
        url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
    ):
        try:
            with httpx.Client(follow_redirects=True, timeout=timeout) as client:
                resp = client.get(candidate, headers=headers)
                if resp.status_code == 200 and len(resp.content) > 512:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(resp.content)
                    logger.info("已下载图片 %s (%s bytes)", target.name, len(resp.content))
                    return True
                logger.debug(
                    "httpx %s → %s (%s bytes)", candidate[:80], resp.status_code, len(resp.content)
                )
        except Exception as exc:
            logger.debug("httpx 下载失败 %s: %s", candidate[:80], exc)

    if profile_dir and profile_dir.exists():
        return _download_via_browser(
            url,
            target,
            profile_dir=profile_dir,
            referer_url=referer,
            cookie=cookie,
        )
    return False


def download_note_images_batch(
    note_url: str,
    items: list[tuple[str, Path]],
    *,
    cookie: str = "",
    profile_dir: Path | None = None,
) -> dict[Path, bool]:
    """在单个浏览器会话中下载笔记的多张图片（轮播触发 + 网络缓存）。"""
    if not items:
        return {}
    if not profile_dir or not profile_dir.exists():
        results: dict[Path, bool] = {}
        for url, target in items:
            results[target] = download_xhs_image(
                url, target, cookie=cookie, referer_url=note_url, profile_dir=profile_dir
            )
        return results

    import concurrent.futures

    try:
        asyncio.get_running_loop()
        in_async = True
    except RuntimeError:
        in_async = False

    if in_async:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                asyncio.run,
                _download_note_images_batch_async(
                    note_url, items, cookie=cookie, profile_dir=profile_dir
                ),
            )
            return future.result()
    return asyncio.run(
        _download_note_images_batch_async(note_url, items, cookie=cookie, profile_dir=profile_dir)
    )


def _download_via_browser(
    url: str,
    target: Path,
    *,
    profile_dir: Path,
    referer_url: str = "",
    cookie: str = "",
) -> bool:
    import concurrent.futures

    try:
        asyncio.get_running_loop()
        in_async = True
    except RuntimeError:
        in_async = False

    if in_async:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                asyncio.run,
                _download_via_browser_async(
                    url,
                    target,
                    profile_dir=profile_dir,
                    referer_url=referer_url,
                    cookie=cookie,
                ),
            )
            return future.result()
    return asyncio.run(
        _download_via_browser_async(
            url,
            target,
            profile_dir=profile_dir,
            referer_url=referer_url,
            cookie=cookie,
        )
    )


async def _prime_carousel(page, *, rounds: int = 8) -> None:
    """切换图文轮播，触发各张高清图加载。"""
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
                for _ in range(rounds):
                    try:
                        await btn.click(timeout=3000)
                    except Exception:
                        pass
                    await asyncio.sleep(0.6)
                break
        except Exception:
            continue


async def _download_note_images_batch_async(
    note_url: str,
    items: list[tuple[str, Path]],
    *,
    cookie: str,
    profile_dir: Path,
) -> dict[Path, bool]:
    from playwright.async_api import async_playwright

    referer = note_url or DEFAULT_HEADERS["Referer"]
    headers = {**DEFAULT_HEADERS, "Referer": referer}
    if cookie:
        headers["Cookie"] = cookie

    captured: dict[str, bytes] = {}
    results: dict[Path, bool] = {}

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=True,
            locale="zh-CN",
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()

            async def on_response(response) -> None:
                if response.status != 200:
                    return
                resp_url = response.url
                if "sns-webpic" not in resp_url and "sns-img" not in resp_url:
                    return
                try:
                    body = await response.body()
                    if len(body) < 512:
                        return
                    fid = resp_url.split("!")[0].rsplit("/", 1)[-1]
                    prev = captured.get(fid)
                    if prev is None or len(body) > len(prev):
                        captured[fid] = body
                except Exception:
                    pass

            page.on("response", on_response)
            if note_url and "/explore/" in note_url:
                await page.goto(note_url, wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(2)
                await _prime_carousel(page, rounds=max(8, len(items) + 2))
                await asyncio.sleep(1.5)

            for url, target in items:
                allow_pre, allow_spec = _url_download_flags(url)
                if not is_downloadable_xhs_image_url(
                    url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
                ):
                    results[target] = False
                    continue

                fid = _image_file_id(url)
                ok = False
                for candidate in cover_download_variants(
                    url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
                ):
                    try:
                        with httpx.Client(follow_redirects=True, timeout=120.0) as client:
                            resp = client.get(candidate, headers=headers)
                            if resp.status_code == 200 and len(resp.content) > 512:
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_bytes(resp.content)
                                logger.info(
                                    "已下载图片 %s (%s bytes)", target.name, len(resp.content)
                                )
                                ok = True
                                break
                    except Exception:
                        pass

                if not ok and fid in captured:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(captured[fid])
                    logger.info(
                        "浏览器缓存已下载图片 %s (%s bytes)",
                        target.name,
                        len(captured[fid]),
                    )
                    ok = True

                if not ok:
                    for candidate in cover_download_variants(
                        url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
                    ):
                        try:
                            response = await context.request.get(
                                candidate,
                                headers={"Referer": referer},
                                timeout=120_000,
                            )
                            if response.ok:
                                body = await response.body()
                                if len(body) > 512:
                                    target.parent.mkdir(parents=True, exist_ok=True)
                                    target.write_bytes(body)
                                    logger.info(
                                        "浏览器 request 已下载图片 %s (%s bytes)",
                                        target.name,
                                        len(body),
                                    )
                                    ok = True
                                    break
                        except Exception:
                            pass

                results[target] = ok
                if not ok:
                    logger.error("图片下载失败: %s", url[:96])
        finally:
            await context.close()
    return results


async def _download_via_browser_async(
    url: str,
    target: Path,
    *,
    profile_dir: Path,
    referer_url: str = "",
    cookie: str = "",
) -> bool:
    if referer_url and "/explore/" in referer_url:
        results = await _download_note_images_batch_async(
            referer_url, [(url, target)], cookie=cookie, profile_dir=profile_dir
        )
        return results.get(target, False)
    return False
