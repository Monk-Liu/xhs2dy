from __future__ import annotations

import asyncio
from pathlib import Path

from migrate.browser.dy_publish import publish_to_douyin
from migrate.config import read_cookie
from migrate.models import NoteRecord, NoteType, UploadResult
from migrate.selectors_loader import get_list
from migrate.uploaders.base import BaseUploader
from migrate.utils.image_prepare import prepare_image_for_douyin, prepare_images_for_upload


class DouyinUploader(BaseUploader):
    """抖音创作者中心上传器（Playwright 浏览器自动化）。"""

    def validate_credentials(self) -> None:
        dy = self.config.douyin
        profile_dir = self.project_root / dy.browser_profile
        cookie = read_cookie(dy.cookie, dy.cookie_file, self.project_root)
        if not profile_dir.exists() and not cookie:
            raise ValueError(
                "请填写 douyin.cookie / douyin.cookie_file，"
                "或先执行 `migrate login dy` 完成浏览器登录"
            )

    async def login(self, *, headless: bool = False) -> None:
        from playwright.async_api import async_playwright

        profile_dir = self.project_root / self.config.douyin.browser_profile
        profile_dir.mkdir(parents=True, exist_ok=True)

        self.logger.info("正在打开抖音创作者中心，请扫码登录…")
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=headless,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(self.config.douyin.creator_url)
            self.logger.info("请在浏览器中扫码登录抖音（登录成功后自动继续）")
            await self._wait_dy_login(page, timeout_seconds=300)
            await context.close()
        self.logger.info("登录态已保存到 %s", profile_dir)

    async def _wait_dy_login(self, page, *, timeout_seconds: int) -> None:
        for _ in range(timeout_seconds // 2):
            body = await page.locator("body").inner_text()
            markers = get_list("douyin", "login_markers") or ["新的创作", "发布视频"]
            if any(m in body for m in markers):
                self.logger.info("检测到抖音创作者中心已登录")
                return
            await asyncio.sleep(2)
        raise TimeoutError(f"登录超时（{timeout_seconds}s），请重试 migrate login dy")

    async def upload_note(
        self, note: NoteRecord, *, publish_mode: str | None = None
    ) -> UploadResult:
        self.validate_credentials()

        image_paths = [
            p
            for m in note.media
            if m.local_path and m.kind != "cover"
            for p in [
                Path(m.local_path)
                if Path(m.local_path).is_absolute()
                else self.project_root / m.local_path
            ]
            if p.exists()
        ]
        if not image_paths and note.note_type != NoteType.VIDEO:
            return UploadResult(
                note_id=note.note_id,
                success=False,
                error="无本地媒体文件，请先完成导出阶段的媒体下载",
            )

        if note.note_type != NoteType.VIDEO:
            prepared = prepare_images_for_upload(image_paths)
            new_media = []
            idx = 0
            for m in note.media:
                if m.kind == "cover" or not m.local_path:
                    continue
                if m.kind == "video":
                    new_media.append(m)
                else:
                    new_media.append(m.model_copy(update={"local_path": str(prepared[idx])}))
                    idx += 1
            note_for_upload = note.model_copy(update={"media": new_media})
        else:
            if not any(m.local_path for m in note.media if m.kind == "video"):
                return UploadResult(
                    note_id=note.note_id,
                    success=False,
                    error="无本地视频文件",
                )
            new_media = []
            for m in note.media:
                if m.kind == "cover" and m.local_path:
                    cover = Path(m.local_path)
                    if not cover.is_absolute():
                        cover = self.project_root / cover
                    dy_cover = cover.with_name("cover_dy.jpg")
                    prepared = prepare_image_for_douyin(cover, dy_cover)
                    new_media.append(m.model_copy(update={"local_path": str(prepared)}))
                elif m.local_path:
                    p = Path(m.local_path)
                    if not p.is_absolute():
                        p = self.project_root / p
                    new_media.append(m.model_copy(update={"local_path": str(p)}))
                else:
                    new_media.append(m)
            note_for_upload = note.model_copy(update={"media": new_media})

        upload_cfg = self.config.douyin.upload
        mode = publish_mode or upload_cfg.publish_mode
        try:
            draft_url = await self._with_browser(
                lambda page: publish_to_douyin(
                    page,
                    note_for_upload,
                    publish_mode=mode,
                    save_as_draft=upload_cfg.save_as_draft,
                    creator_url=self.config.douyin.creator_url,
                )
            )
            return UploadResult(note_id=note.note_id, success=True, draft_url=draft_url)
        except Exception as exc:
            self.logger.exception("上传失败 note_id=%s", note.note_id)
            return UploadResult(note_id=note.note_id, success=False, error=str(exc))

    async def _with_browser(self, callback):
        from playwright.async_api import async_playwright

        dy = self.config.douyin
        profile_dir = self.project_root / dy.browser_profile
        upload_cfg = dy.upload

        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=upload_cfg.headless,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                return await callback(page)
            finally:
                await context.close()
