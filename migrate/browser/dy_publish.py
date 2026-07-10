from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from playwright.async_api import Page

from migrate.models import NoteRecord, NoteType
from migrate.selectors_loader import get_list, get_selector

logger = logging.getLogger(__name__)

UPLOAD_HUB = get_selector("douyin", "urls", "upload_hub") or "/creator-micro/content/upload"
IMAGE_EDITOR = get_selector("douyin", "urls", "image_editor") or "/creator-micro/content/post/image"
VIDEO_EDITOR_PATHS = tuple(
    get_list("douyin", "urls", "video_editor_paths") or ["/content/post/video", "/content/publish"]
)


async def publish_to_douyin(
    page: Page,
    note: NoteRecord,
    *,
    publish_mode: str = "stash",
    save_as_draft: bool = True,
    creator_url: str = "https://creator.douyin.com",
) -> str:
    mode = publish_mode
    if publish_mode == "stash" and not save_as_draft:
        mode = "private"

    media_paths = [
        Path(p)
        for p in (m.local_path for m in note.media if m.local_path)
        if p and Path(p).exists()
    ]
    if not media_paths:
        raise ValueError("没有可用的本地媒体文件")

    if note.note_type == NoteType.VIDEO:
        video_path = next(
            (p for p in media_paths if p.suffix.lower() in {".mp4", ".mov", ".webm"}),
            media_paths[-1],
        )
        cover_path = _pick_cover_path(note)
        await _upload_video(page, creator_url, video_path, note, cover_path=cover_path)
    else:
        image_paths = [
            p for p in media_paths if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
        ]
        if not image_paths:
            image_paths = media_paths
        await _upload_images(page, creator_url, image_paths, note)

    if mode in ("private", "public"):
        visibility = _visibility_label(mode)
        has_custom_cover = note.note_type == NoteType.VIDEO and _pick_cover_path(note) is not None
        await _publish_now(
            page,
            note.title,
            visibility=visibility,
            is_video=note.note_type == NoteType.VIDEO,
            use_custom_cover=has_custom_cover,
        )
    else:
        await _dismiss_onboarding_modals(page)
        await _click_stash(page)

    return page.url


def _visibility_label(mode: str) -> str:
    if mode == "public":
        return get_selector("douyin", "publish", "visibility_public") or "公开"
    return get_selector("douyin", "publish", "visibility_private") or "仅自己可见"


async def _upload_images(
    page: Page, creator_url: str, image_paths: list[Path], note: NoteRecord
) -> None:
    """
    图文上传流程（参考 social-auto-upload DouYinNote）：
    1. 进入上传中心 → 点「发布图文」
    2. 一次性 batch 上传全部图片（首张即封面，无需单独传封面）
    3. 等待跳转到 post/image 编辑页
    4. 填写标题/正文
    """
    base = creator_url.rstrip("/")
    await page.goto(f"{base}{UPLOAD_HUB}", wait_until="domcontentloaded", timeout=90000)
    await asyncio.sleep(2)

    tab = page.get_by_text(
        get_selector("douyin", "image_upload", "tab_text") or "发布图文", exact=True
    )
    await tab.wait_for(state="visible", timeout=30000)
    await tab.click()
    await asyncio.sleep(1)

    files = [str(p.resolve()) for p in image_paths]
    upload_input = page.locator(
        get_selector("douyin", "image_upload", "file_input")
        or "div[class^='container'] input[accept*='image']"
    )
    if await upload_input.count() == 0:
        upload_input = page.locator(
            get_selector("douyin", "image_upload", "file_input_fallback")
            or 'input[type="file"][accept*="image"]'
        ).first
    else:
        upload_input = upload_input.first

    logger.info("批量上传 %d 张图片", len(files))
    await upload_input.set_input_files(files)

    await _wait_image_editor(page)
    await asyncio.sleep(1)
    await _dismiss_onboarding_modals(page)
    await _fill_note_metadata(page, note)


async def _wait_image_editor(page: Page, *, timeout_s: float = 120) -> None:
    """上传成功后页面会跳转到 post/image 编辑页。"""
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        if IMAGE_EDITOR in page.url:
            logger.info("已进入图文编辑页: %s", page.url)
            return
        await asyncio.sleep(0.5)
    debug_dir = Path(__file__).resolve().parents[2] / "data" / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(debug_dir / "upload_stuck.png"), full_page=True)
    raise TimeoutError(f"图片上传后未进入编辑页，当前 URL: {page.url}")


async def _fill_note_metadata(page: Page, note: NoteRecord) -> None:
    title = (note.extra.get("dy_title") or note.title or "")[:30]
    description = (note.extra.get("dy_desc") or note.content or "").strip()
    tags = note.extra.get("dy_tags") or note.tags or []

    title_input = page.locator(
        get_selector("douyin", "metadata", "title_input")
        or 'input[placeholder*="填写作品标题"], input[placeholder*="标题"]'
    ).first
    await title_input.wait_for(state="visible", timeout=120000)
    if title:
        await title_input.fill(title)

    editor = page.locator(
        get_selector("douyin", "metadata", "editor") or 'div.zone-container[contenteditable="true"]'
    ).first
    if await editor.count() == 0:
        editor = page.locator(
            get_selector("douyin", "metadata", "editor_fallback") or '[contenteditable="true"]'
        ).first
    await editor.wait_for(state="visible", timeout=120000)
    await editor.click()
    await page.keyboard.press("Control+KeyA")
    await page.keyboard.press("Delete")
    if description:
        await page.keyboard.insert_text(description)
        logger.info("已填写作品描述 (%d 字)", len(description))
    else:
        logger.warning("作品描述为空，请检查小红书导出是否包含正文")

    await _fill_tags(page, tags)


async def _fill_tags(page: Page, tags: list[str]) -> None:
    for tag in tags[:5]:
        tag_clean = tag.lstrip("#").strip()
        if not tag_clean:
            continue
        await page.keyboard.insert_text(f" #{tag_clean}")
        await asyncio.sleep(0.8)
        option = page.locator(f'[data-mention="#{tag_clean}"], .mention-item, .tag-item').first
        if await option.count() > 0:
            try:
                await option.click(timeout=1500)
            except Exception:
                await page.keyboard.press("Enter")
        else:
            await page.keyboard.press("Enter")
        await asyncio.sleep(0.4)


async def _upload_video(
    page: Page,
    creator_url: str,
    video_path: Path,
    note: NoteRecord,
    *,
    cover_path: Path | None = None,
) -> None:
    """视频上传（参考 social-auto-upload DouYinVideo）。"""
    upload_url = f"{creator_url.rstrip('/')}{UPLOAD_HUB}"
    await page.goto(upload_url, wait_until="domcontentloaded", timeout=90000)
    await asyncio.sleep(2)

    file_input = page.locator("div[class^='container'] input").first
    if await file_input.count() == 0:
        file_input = page.locator('input[type="file"][accept*="video"]').first
    await file_input.wait_for(state="attached", timeout=60000)
    logger.info("上传视频: %s", video_path.name)
    await file_input.set_input_files(str(video_path.resolve()))

    await _wait_video_editor(page)
    await _wait_video_transcoded(page, video_path)
    await _dismiss_onboarding_modals(page)
    await _fill_note_metadata(page, note)
    if cover_path:
        await _set_video_thumbnail(page, cover_path)
    else:
        logger.warning("未找到小红书封面，发布时将使用抖音推荐封面")


async def _wait_video_editor(page: Page, *, timeout_s: float = 120) -> None:
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        url = page.url
        if any(p in url for p in VIDEO_EDITOR_PATHS):
            logger.info("已进入视频编辑页: %s", url)
            return
        await asyncio.sleep(0.5)
    raise TimeoutError(f"视频上传后未进入编辑页，当前 URL: {page.url}")


async def _wait_video_transcoded(
    page: Page, video_path: Path | None = None, *, timeout_s: float = 900
) -> None:
    """等待视频上传/转码完成（以「重新上传」出现为准，参考 social-auto-upload）。"""
    deadline = asyncio.get_event_loop().time() + timeout_s
    last_log = 0.0
    while asyncio.get_event_loop().time() < deadline:
        try:
            if await page.locator('[class^="long-card"] div:has-text("重新上传")').count() > 0:
                logger.info("视频上传/转码完成")
                await asyncio.sleep(2)
                return
        except Exception:
            pass

        if await page.locator('div.progress-div > div:has-text("上传失败")').count() > 0:
            if video_path:
                logger.warning("检测到上传失败，重新上传视频")
                await page.locator('div.progress-div [class^="upload-btn-input"]').set_input_files(
                    str(video_path.resolve())
                )
            else:
                raise RuntimeError("视频上传失败")

        now = asyncio.get_event_loop().time()
        if now - last_log > 20:
            logger.info("等待视频上传/转码…")
            last_log = now
        await asyncio.sleep(2)

    raise TimeoutError("视频上传/转码超时")


async def _set_video_thumbnail(page: Page, cover_path: Path) -> None:
    """上传自定义封面（竖/横版自动判断，参考 social-auto-upload set_thumbnail）。"""
    from PIL import Image

    cover_path = cover_path.resolve()
    with Image.open(cover_path) as im:
        is_portrait = im.height > im.width

    logger.info(
        "上传小红书封面: %s (%s)",
        cover_path.name,
        "竖版" if is_portrait else "横版",
    )
    await page.evaluate(
        "() => document.querySelectorAll('.shepherd-element,.shepherd-modal-overlay-container').forEach(e=>e.remove())"
    )
    await page.get_by_text("选择封面", exact=True).first.click(force=True)
    cover_modal = page.locator("div.dy-creator-content-modal").first
    await cover_modal.wait_for(state="visible", timeout=20000)
    await asyncio.sleep(1.5)

    cover_upload = cover_modal.locator("input.semi-upload-hidden-input").nth(1)
    tab = "设置竖封面" if is_portrait else "设置横封面"
    try:
        await cover_modal.get_by_text(tab, exact=True).first.click(timeout=3000)
        await asyncio.sleep(0.8)
    except Exception:
        pass

    await cover_upload.set_input_files(str(cover_path))
    await asyncio.sleep(3)
    done = cover_modal.get_by_role("button", name="完成", exact=True).first
    await done.click()
    await asyncio.sleep(2)
    for label in ("确定", "完成", "应用"):
        btn = page.get_by_role("button", name=label, exact=True)
        if await btn.count() > 0:
            try:
                await btn.first.click(timeout=3000)
                await asyncio.sleep(1)
            except Exception:
                pass
    try:
        await cover_modal.wait_for(state="hidden", timeout=8000)
    except Exception:
        close = cover_modal.locator(".semi-modal-close").first
        if await close.count() > 0:
            await close.click(force=True)
        else:
            await page.keyboard.press("Escape")
        await asyncio.sleep(1)
    logger.info("小红书封面已应用")


def _pick_cover_path(note: NoteRecord, project_root: Path | None = None) -> Path | None:
    root = project_root or Path.cwd()
    for item in note.media:
        if item.kind == "cover" and item.local_path:
            path = Path(item.local_path)
            if not path.is_absolute():
                path = root / path
            if path.exists():
                return path
    return None


async def _handle_auto_video_cover(page: Page) -> None:
    """发布前设置推荐封面（参考 social-auto-upload）。"""
    hint = page.get_by_text("请设置封面后再发布").first
    need_cover = False
    try:
        need_cover = await hint.count() > 0 and await hint.is_visible()
    except Exception:
        need_cover = False

    recommend = page.locator('[class^="recommendCover-"]').first
    if not need_cover and await recommend.count() == 0:
        return

    if await recommend.count() == 0:
        return

    logger.info("设置视频推荐封面")
    try:
        await recommend.click()
        await asyncio.sleep(1)
        confirm = page.get_by_text("是否确认应用此封面").first
        if await confirm.count() > 0 and await confirm.is_visible():
            await page.get_by_role("button", name="确定").click()
            await asyncio.sleep(1)
    except Exception as exc:
        logger.warning("推荐封面选择失败: %s", exc)


async def _ensure_video_cover(page: Page) -> None:
    """兼容旧调用。"""
    await _handle_auto_video_cover(page)


async def _dismiss_onboarding_modals(page: Page) -> None:
    """关闭新手引导等弹窗。图文上传不要点「封面-保存」，那是视频封面逻辑。"""
    for _ in range(8):
        modal = page.locator(".semi-modal-wrap")
        if await modal.count() == 0:
            return
        try:
            modal_text = await modal.first.inner_text(timeout=2000)
        except Exception:
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.4)
            continue

        if "封面" in modal_text:
            for label in ("取消", "关闭"):
                if await _click_modal_button(page, exact=label):
                    break
            else:
                close = page.locator(".semi-modal-wrap .semi-modal-close").first
                if await close.count() > 0:
                    await close.click(force=True)
                else:
                    await page.keyboard.press("Escape")
            await asyncio.sleep(0.5)
            continue

        clicked = False
        for label in ("知道了", "确定", "完成", "跳过"):
            if await _click_modal_button(page, exact=label):
                clicked = True
                await asyncio.sleep(0.6)
                break
        if not clicked:
            await page.keyboard.press("Escape")
        await asyncio.sleep(0.4)


async def _click_modal_button(page: Page, *, exact: str) -> bool:
    buttons = page.locator(".semi-modal-wrap button")
    count = await buttons.count()
    for i in range(count):
        text = (await buttons.nth(i).inner_text()).strip()
        if text == exact:
            await buttons.nth(i).click(timeout=5000, force=True)
            return True
    return False


async def _click_stash(page: Page) -> None:
    await _dismiss_onboarding_modals(page)

    stash = page.get_by_role("button", name="暂存离开")
    if await stash.count() == 0:
        stash = page.locator('button:has-text("暂存离开")').first
    if await stash.count() == 0:
        raise RuntimeError("未找到「暂存离开」按钮")
    await stash.first.scroll_into_view_if_needed(timeout=5000)
    await stash.first.click(force=True)
    await asyncio.sleep(2)

    for label in ("确定", "保存", "暂存离开"):
        if await _click_modal_button(page, exact=label):
            await asyncio.sleep(1.5)
            break

    await _verify_stash_saved(page)


async def _publish_now(
    page: Page,
    title: str = "",
    *,
    visibility: str,
    is_video: bool = False,
    use_custom_cover: bool = False,
) -> None:
    """填写可见范围后立即发布（公开 / 仅自己可见）。"""
    await _dismiss_onboarding_modals(page)
    if not use_custom_cover:
        await _handle_auto_video_cover(page)
    await _select_visibility(page, visibility)
    await _dismiss_onboarding_modals(page)
    if not use_custom_cover:
        await _handle_auto_video_cover(page)
    if is_video:
        await _publish_video_with_retry(page, title, use_custom_cover=use_custom_cover)
    else:
        await _click_publish(page)
        await _confirm_publish_modal(page)
        await _wait_publish_done(page, title=title, is_video=False)


async def _publish_private(
    page: Page, title: str = "", *, is_video: bool = False, use_custom_cover: bool = False
) -> None:
    """兼容旧调用：等同仅自己可见发布。"""
    await _publish_now(
        page,
        title,
        visibility=_visibility_label("private"),
        is_video=is_video,
        use_custom_cover=use_custom_cover,
    )


async def _publish_video_with_retry(
    page: Page, title: str = "", *, timeout_s: float = 180, use_custom_cover: bool = False
) -> None:
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        try:
            await page.evaluate(
                "() => { document.querySelectorAll('.shepherd-element, .shepherd-modal-overlay-container, [class*=\"mention-wrapper\"]').forEach(e => e.remove()); }"
            )
            if not use_custom_cover:
                await _handle_auto_video_cover(page)
            publish = page.get_by_role("button", name="发布", exact=True)
            if await publish.count() == 0:
                publish = page.locator("button").filter(has_text=re.compile(r"^发布$"))
            if await publish.count() == 0:
                raise RuntimeError("未找到「发布」按钮")
            await publish.last.scroll_into_view_if_needed(timeout=5000)
            await publish.last.click(force=True)
            await page.wait_for_url("**/creator-micro/content/manage**", timeout=20000)
            logger.info("视频发布成功，已跳转作品管理")
            if title and await _verify_in_manage(page, title, strict=False):
                logger.info("作品管理页已找到: %s", title)
            elif title:
                logger.warning(
                    "作品管理页未找到完整标题 %r，但已跳转作品管理，视为发布成功", title[:20]
                )
            return
        except Exception as exc:
            logger.info("视频发布重试: %s", exc)
            await _confirm_publish_modal(page)
            if not use_custom_cover:
                await _handle_auto_video_cover(page)
            await asyncio.sleep(1.5)

    debug_dir = Path(__file__).resolve().parents[2] / "data" / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(debug_dir / "video_publish_failed.png"), full_page=True)
    body = await page.locator("body").inner_text()
    (debug_dir / "video_publish_failed.txt").write_text(
        f"URL: {page.url}\n\n{body[:6000]}", encoding="utf-8"
    )
    raise RuntimeError("视频发布失败，请到创作者中心手动检查")


async def _select_visibility(page: Page, label: str) -> None:
    section = page.get_by_text("发布设置", exact=False).first
    if await section.count() > 0:
        try:
            await section.scroll_into_view_if_needed(timeout=5000)
        except Exception:
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    else:
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    await asyncio.sleep(0.6)

    for loc in (
        page.get_by_text(label, exact=True),
        page.locator(f'label:has-text("{label}")'),
        page.locator(f'[class*="radio"]:has-text("{label}")'),
    ):
        count = await loc.count()
        for i in range(count):
            try:
                await loc.nth(i).scroll_into_view_if_needed(timeout=3000)
                await loc.nth(i).click(timeout=5000)
                logger.info("已选择可见范围: %s", label)
                return
            except Exception:
                continue
    logger.warning("未能选中「%s」，将尝试直接发布", label)


async def _click_publish(page: Page) -> None:
    publish = page.get_by_role("button", name="发布", exact=True)
    if await publish.count() == 0:
        publish = page.locator("button").filter(has_text=re.compile(r"^发布$"))
    if await publish.count() == 0:
        raise RuntimeError("未找到「发布」按钮")
    await publish.last.scroll_into_view_if_needed(timeout=5000)
    await publish.last.click(force=True)
    await asyncio.sleep(2)


async def _confirm_publish_modal(page: Page) -> None:
    for _ in range(6):
        modal = page.locator(".semi-modal-wrap")
        if await modal.count() == 0:
            return
        try:
            text = await modal.first.inner_text(timeout=2000)
        except Exception:
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.4)
            continue
        for label in ("发布", "确定", "确认发布", "继续发布"):
            if label in text and await _click_modal_button(page, exact=label):
                await asyncio.sleep(2)
                break
        else:
            await page.keyboard.press("Escape")
        await asyncio.sleep(0.5)


async def _wait_publish_done(
    page: Page, *, timeout_s: float = 60, title: str = "", is_video: bool = False
) -> None:
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        if "creator-micro/content/manage" in page.url:
            logger.info("已跳转到作品管理")
            if title and not await _verify_in_manage(page, title, strict=is_video):
                if is_video:
                    raise RuntimeError(f"作品管理页未找到: {title[:20]}")
            return
        body = await page.locator("body").inner_text()
        if any(
            kw in body for kw in ("发布失败", "请稍后重试", "不符合", "请上传视频", "请设置封面")
        ):
            await _handle_auto_video_cover(page)
            if "请设置封面" in body:
                raise RuntimeError(f"发布失败（需设置封面）: {body[:500]}")
            raise RuntimeError(f"发布失败: {body[:500]}")
        await asyncio.sleep(1.5)

    if title and await _verify_in_manage(page, title, optional=True, strict=False):
        logger.info("在作品管理中确认发布成功: %s", title)
        return

    body = await page.locator("body").inner_text()
    debug_dir = Path(__file__).resolve().parents[2] / "data" / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(debug_dir / "publish_failed.png"), full_page=True)
    (debug_dir / "publish_failed.txt").write_text(
        f"URL: {page.url}\n\n{body[:6000]}", encoding="utf-8"
    )
    raise RuntimeError("发布未完成，请到创作者中心手动检查")


async def _verify_in_manage(
    page: Page, title: str, *, optional: bool = False, strict: bool = False
) -> bool:
    manage_url = "https://creator.douyin.com/creator-micro/content/manage"
    if "content/manage" not in page.url:
        await page.goto(manage_url, wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(3)
    body = await page.locator("body").inner_text()
    key = title[:10].strip()
    if key and key in body:
        logger.info("作品管理页已找到: %s", title)
        return True
    if optional and not strict:
        return False
    if strict:
        logger.error("作品管理页未找到标题 %r", title)
        return False
    logger.warning("作品管理页未找到标题 %r，请手动确认", title)
    return False


async def _verify_stash_saved(page: Page) -> None:
    await asyncio.sleep(1.5)
    body = await page.locator("body").inner_text()
    if any(kw in body for kw in ("保存成功", "已暂存", "草稿保存成功", "已保存至草稿")):
        logger.info("检测到草稿保存成功提示")
        return
    if "creator-micro/content/manage" in page.url:
        logger.info("已跳转到内容管理页")
        return
    if await page.locator(".semi-modal-wrap").count() > 0:
        raise RuntimeError("暂存后仍有弹窗未关闭，草稿可能未保存")
    logger.warning("未检测到明确的暂存成功信号；请在「新的创作 → 发布图文」页查看")
