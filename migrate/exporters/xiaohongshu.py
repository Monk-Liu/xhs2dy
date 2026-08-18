from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from migrate.browser.xhs_scraper import XhsBrowserScraper, login_interactive
from migrate.config import read_cookie
from migrate.exporters.base import BaseExporter
from migrate.models import Manifest, MediaItem, NoteRecord, NoteType
from migrate.state import PipelineState
from migrate.utils.export_validate import validate_exported_note
from migrate.utils.image_prepare import prepare_image_for_douyin
from migrate.utils.media_info import probe_media
from migrate.utils.video_cover import extract_cover_from_video
from migrate.utils.xhs_download import download_note_images_batch, download_xhs_image
from migrate.utils.xhs_media import is_downloadable_xhs_image_url

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.xiaohongshu.com/",
}


class XiaohongshuExporter(BaseExporter):
    """小红书笔记导出器（Playwright 拦截 API + httpx 下载媒体）。"""

    def validate_credentials(self) -> None:
        xhs = self.config.xiaohongshu
        if not xhs.profile_url and not xhs.user_id:
            raise ValueError(
                "请在 config.yaml 中填写 xiaohongshu.profile_url 或 xiaohongshu.user_id"
            )
        profile_dir = self.project_root / xhs.browser_profile
        cookie = read_cookie(xhs.cookie, xhs.cookie_file, self.project_root)
        if not profile_dir.exists() and not cookie:
            raise ValueError(
                "请先执行 migrate login xhs 登录，"
                "或填写 xiaohongshu.cookie / secrets/xhs_cookie.txt"
            )

    def export(self, *, limit: int | None = None, full: bool = False) -> Manifest:
        self.validate_credentials()
        return asyncio.run(self.export_async(limit=limit, full=full))

    async def export_async(
        self, *, limit: int | None = None, full: bool = False, dry_run: bool = False
    ) -> Manifest:
        self.validate_credentials()
        if dry_run:
            pending = await self.preview_pending_async(limit=limit, full=full)
            self.logger.info("dry-run: 待导出 %d 条", len(pending))
            return Manifest(
                profile_url=self.config.xiaohongshu.profile_url,
                notes=[],
            )
        if full:
            return await self._export_full_resilient()
        return await self._export_incremental(limit=limit)

    async def preview_pending_async(
        self, *, limit: int | None = None, full: bool = False
    ) -> list[dict]:
        """列出将要导出的笔记摘要（不下载媒体）。"""
        from migrate.browser.xhs_scraper import _select_summaries

        xhs = self.config.xiaohongshu
        user_id = xhs.user_id or self._resolve_user_id(xhs.profile_url)
        profile_dir = self.project_root / xhs.browser_profile
        state = PipelineState(self.project_root / self.config.pipeline.state_file)

        scraper = XhsBrowserScraper(
            profile_dir,
            headless=xhs.export.headless,
            note_type_filter=xhs.export.note_type,
            max_notes=0,
            pick_order=xhs.export.pick_order,
            preserve_original=xhs.export.preserve_original,
        )
        cookie = read_cookie(xhs.cookie, xhs.cookie_file, self.project_root)
        summaries = await scraper._collect_summaries(user_id, xhs.profile_url, cookie_str=cookie)

        if full:
            skip_ids = state.note_ids_export_ok()
            max_pick = 0
        else:
            skip_ids = state.note_ids_skip_export()
            max_pick = xhs.export.max_notes

        ordered = _select_summaries(summaries, max_pick, xhs.export.pick_order)
        pending = [s for s in ordered if s["note_id"] not in skip_ids]
        batch_limit = self._resolve_batch_limit(limit) if not full else 0
        if batch_limit > 0:
            pending = pending[:batch_limit]
        return pending

    async def _export_full_resilient(self) -> Manifest:
        """按时间顺序全量导出：单浏览器会话，失败仅记录原因并继续。"""
        xhs = self.config.xiaohongshu
        user_id = xhs.user_id or self._resolve_user_id(xhs.profile_url)
        profile_dir = self.project_root / xhs.browser_profile
        out_path = self.output_path()
        state = PipelineState(self.project_root / self.config.pipeline.state_file)
        skip_ids = state.note_ids_export_ok()

        scraper = XhsBrowserScraper(
            profile_dir,
            headless=xhs.export.headless,
            note_type_filter=xhs.export.note_type,
            max_notes=0,
            pick_order=xhs.export.pick_order,
            preserve_original=xhs.export.preserve_original,
            skip_note_ids=skip_ids,
            note_delay_seconds=xhs.export.note_delay_seconds,
        )
        cookie = read_cookie(xhs.cookie, xhs.cookie_file, self.project_root)

        self.logger.info("开始全量导出，跳过已 OK 的 %d 条", len(skip_ids))
        records, scrape_failures = await scraper.scrape_sequential_resilient(
            user_id, xhs.profile_url, cookie_str=cookie
        )
        cookie = scraper.cookie_str or cookie
        self._persist_cookie(cookie)

        existing: dict[str, NoteRecord] = {}
        if out_path.exists():
            for note in Manifest.load(out_path).notes:
                existing[note.note_id] = note

        report: dict = {
            "started_at": datetime.now().isoformat(),
            "skipped_ok": sorted(skip_ids),
            "success": [],
            "failed": [],
        }

        for fail in scrape_failures:
            state.mark_export_failed(
                fail["note_id"],
                fail["error"],
                title=fail.get("title", ""),
                phase=fail.get("phase", "scrape"),
            )
            report["failed"].append(fail)
            self.logger.warning("抓取失败 %s: %s", fail["note_id"], fail["error"])
        state.save()

        for record in records:
            note_id = record.note_id
            try:
                if xhs.export.download_media:
                    record = self._download_media(record, cookie, use_browser_download=True)
            except Exception as exc:
                state.mark_export_failed(
                    note_id, f"媒体下载异常: {exc}", title=record.title, phase="download"
                )
                report["failed"].append(
                    {
                        "note_id": note_id,
                        "title": record.title,
                        "error": str(exc),
                        "phase": "download",
                    }
                )
                existing[note_id] = record
                self._save_manifest_partial(existing, out_path, xhs.profile_url, user_id)
                state.save()
                continue

            issues = validate_exported_note(record, self.project_root)
            existing[note_id] = record
            self._save_manifest_partial(existing, out_path, xhs.profile_url, user_id)

            if issues:
                err = "; ".join(issues)
                state.mark_export_failed(note_id, err, title=record.title, phase="validate")
                report["failed"].append(
                    {
                        "note_id": note_id,
                        "title": record.title,
                        "error": err,
                        "phase": "validate",
                    }
                )
                self.logger.warning("校验未通过 %s: %s", note_id, err)
            else:
                state.mark_exported(note_id, title=record.title, export_ok=True, error=None)
                report["success"].append({"note_id": note_id, "title": record.title})
                self.logger.info("导出成功 %s", note_id)
            state.save()

        report["finished_at"] = datetime.now().isoformat()
        report["success_count"] = len(report["success"])
        report["failed_count"] = len(report["failed"])
        report_path = self.project_root / self.config.pipeline.log_dir / "export_report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.logger.info(
            "全量导出完成：成功 %d，失败 %d → %s",
            report["success_count"],
            report["failed_count"],
            report_path,
        )

        merged = sorted(
            existing.values(),
            key=lambda n: (n.published_at is None, n.published_at or n.note_id),
        )
        return Manifest(profile_url=xhs.profile_url or f"profile/{user_id}", notes=merged)

    @staticmethod
    def _save_manifest_partial(
        existing: dict[str, NoteRecord],
        out_path: Path,
        profile_url: str,
        user_id: str,
    ) -> None:
        merged = sorted(
            existing.values(),
            key=lambda n: (n.published_at is None, n.published_at or n.note_id),
        )
        Manifest(profile_url=profile_url or f"profile/{user_id}", notes=merged).save(out_path)

    async def login(self, *, headless: bool = False) -> None:
        xhs = self.config.xiaohongshu
        profile_dir = self.project_root / xhs.browser_profile
        await login_interactive(profile_dir, headless=headless)
        secret_cookie = self.project_root / xhs.cookie_file
        temp_cookie = profile_dir.parent / "xhs_cookies.json"
        if temp_cookie.exists():
            cookie_str = temp_cookie.read_text(encoding="utf-8").strip()
            secret_cookie.parent.mkdir(parents=True, exist_ok=True)
            secret_cookie.write_text(cookie_str, encoding="utf-8")
            self.logger.info("Cookie 已写入 %s", secret_cookie)

    def _persist_cookie(self, cookie_str: str) -> None:
        """把当前 session cookie 写回 secrets，避免下次用过期文件覆盖 profile。"""
        if not cookie_str.strip() or "web_session=" not in cookie_str:
            return
        xhs = self.config.xiaohongshu
        secret_cookie = self.project_root / xhs.cookie_file
        secret_cookie.parent.mkdir(parents=True, exist_ok=True)
        secret_cookie.write_text(cookie_str.strip(), encoding="utf-8")
        temp_cookie = self.project_root / xhs.browser_profile
        sibling = temp_cookie.parent / "xhs_cookies.json"
        sibling.write_text(cookie_str.strip(), encoding="utf-8")
        self.logger.info("已刷新登录 cookie → %s", secret_cookie)

    async def _export_incremental(self, *, limit: int | None = None) -> Manifest:
        xhs = self.config.xiaohongshu
        user_id = xhs.user_id or self._resolve_user_id(xhs.profile_url)
        profile_dir = self.project_root / xhs.browser_profile
        out_path = self.output_path()
        state = PipelineState(self.project_root / self.config.pipeline.state_file)

        batch_limit = self._resolve_batch_limit(limit)
        skip_ids = state.note_ids_skip_export()
        if skip_ids:
            self.logger.info("跳过 %d 条已完整导出/已发抖音的笔记", len(skip_ids))

        scraper = XhsBrowserScraper(
            profile_dir,
            headless=xhs.export.headless,
            note_type_filter=xhs.export.note_type,
            max_notes=xhs.export.max_notes,
            pick_order=xhs.export.pick_order,
            preserve_original=xhs.export.preserve_original,
            skip_note_ids=skip_ids,
            note_delay_seconds=xhs.export.note_delay_seconds,
        )
        cookie = read_cookie(xhs.cookie, xhs.cookie_file, self.project_root)

        effective_limit = batch_limit if batch_limit > 0 else xhs.export.max_notes
        if effective_limit == 0:
            notes = await scraper.scrape_profile(user_id, xhs.profile_url, cookie_str=cookie)
        else:
            notes = await scraper.scrape_batch(
                user_id,
                xhs.profile_url,
                limit=effective_limit,
                cookie_str=cookie,
            )

        cookie = scraper.cookie_str or cookie
        self._persist_cookie(cookie)
        if xhs.export.download_media:
            notes = [self._download_media(n, cookie) for n in notes]

        existing: dict[str, NoteRecord] = {}
        if out_path.exists():
            for note in Manifest.load(out_path).notes:
                existing[note.note_id] = note

        for note in notes:
            existing[note.note_id] = note

        merged = sorted(
            existing.values(),
            key=lambda n: (n.published_at is None, n.published_at or n.note_id),
        )

        manifest = Manifest(profile_url=xhs.profile_url or f"profile/{user_id}", notes=merged)
        manifest.save(out_path)

        for note in notes:
            issues = validate_exported_note(note, self.project_root)
            export_ok = not issues
            if state.is_published_dy(note.note_id):
                self.logger.info(
                    "已发抖音，仅更新本地导出: %s (%s)",
                    note.note_id,
                    "通过" if export_ok else "; ".join(issues),
                )
                state.mark_exported(
                    note.note_id,
                    title=note.title,
                    export_ok=export_ok,
                    error="; ".join(issues) if issues else None,
                )
            else:
                state.mark_exported(
                    note.note_id,
                    title=note.title,
                    export_ok=export_ok,
                    error="; ".join(issues) if issues else None,
                )
        state.save()

        self.logger.info(
            "本批导出 %d 条，manifest 共 %d 条 → %s",
            len(notes),
            len(merged),
            out_path,
        )
        return manifest

    def _resolve_batch_limit(self, limit: int | None) -> int:
        xhs = self.config.xiaohongshu
        if limit is not None:
            return limit
        if xhs.export.batch_size > 0:
            return xhs.export.batch_size
        return xhs.export.max_notes

    async def refetch_note_async(self, note_id: str, *, source_url: str = "") -> NoteRecord:
        """重新抓取并下载单条笔记，合并写入 manifest。"""
        xhs = self.config.xiaohongshu
        user_id = xhs.user_id or self._resolve_user_id(xhs.profile_url)
        profile_dir = self.project_root / xhs.browser_profile
        manifest_path = self.output_path()
        hint: NoteRecord | None = None
        if manifest_path.exists():
            for note in Manifest.load(manifest_path).notes:
                if note.note_id == note_id:
                    hint = note
                    break

        scraper = XhsBrowserScraper(
            profile_dir,
            headless=xhs.export.headless,
            note_type_filter=xhs.export.note_type,
            max_notes=xhs.export.max_notes,
            pick_order=xhs.export.pick_order,
            preserve_original=xhs.export.preserve_original,
        )
        cookie = read_cookie(xhs.cookie, xhs.cookie_file, self.project_root)
        hint_dict = None
        if hint:
            hint_dict = {
                "title": hint.title,
                "content": hint.content,
                "note_type": hint.note_type.value
                if hasattr(hint.note_type, "value")
                else str(hint.note_type),
                "source_url": hint.source_url,
            }
        if source_url:
            hint_dict = hint_dict or {}
            hint_dict["source_url"] = source_url
        record = await scraper.refetch_one(
            note_id,
            user_id,
            xhs.profile_url,
            cookie_str=cookie,
            hint=hint_dict,
        )
        if record is None:
            raise RuntimeError(f"重新抓取失败: {note_id}")

        cookie = scraper.cookie_str or cookie
        self._persist_cookie(cookie)
        if xhs.export.download_media:
            record = self._download_media(record, cookie)

        if manifest_path.exists():
            manifest = Manifest.load(manifest_path)
            notes = [record if n.note_id == note_id else n for n in manifest.notes]
            if not any(n.note_id == note_id for n in notes):
                notes.append(record)
        else:
            notes = [record]
        manifest = Manifest(profile_url=xhs.profile_url or f"profile/{user_id}", notes=notes)
        manifest.save(manifest_path)
        self.logger.info("已更新 manifest 中的笔记: %s", note_id)
        return record

    def _resolve_user_id(self, profile_url: str) -> str:
        if not profile_url:
            raise ValueError("profile_url 为空")
        path = urlparse(profile_url).path.rstrip("/")
        user_id = path.split("/")[-1]
        if not user_id:
            raise ValueError(f"无法从 URL 解析 user_id: {profile_url}")
        return user_id

    def _download_media(
        self, note: NoteRecord, cookie: str, *, use_browser_download: bool = True
    ) -> NoteRecord:
        if not note.media:
            return note

        xhs = self.config.xiaohongshu
        preserve = xhs.export.preserve_original
        out_dir = self.project_root / xhs.export.output_dir / note.note_id
        out_dir.mkdir(parents=True, exist_ok=True)

        updated_media: list[MediaItem] = []
        media_idx = 0
        pending_downloads: list[tuple[MediaItem, str, Path]] = []

        for item in note.media:
            if item.kind == "cover":
                stem = "cover"
            else:
                stem = f"{media_idx:02d}"
                media_idx += 1
            if item.kind == "cover" and item.local_path and Path(item.local_path).exists():
                path = Path(item.local_path)
                if preserve:
                    target = path
                else:
                    target = prepare_image_for_douyin(path, out_dir / "cover.jpg")
                updated_media.append(self._attach_media_meta(item, target))
                continue
            if item.local_path and Path(item.local_path).exists():
                updated_media.append(self._attach_media_meta(item, Path(item.local_path)))
                continue
            if not item.url:
                updated_media.append(item)
                continue
            if isinstance(stem, int):
                stem = f"{stem:02d}"
            ext = _guess_ext(item.url, item.kind)
            raw_target = out_dir / f"{stem}.{ext}"
            if item.kind in {"image", "cover"} and use_browser_download:
                pending_downloads.append((item, stem, raw_target))
            else:
                local_path = self._download_single(
                    item,
                    out_dir,
                    stem,
                    cookie,
                    preserve=preserve,
                    use_browser_download=use_browser_download,
                    referer_url=note.source_url,
                )
                updated_media.append(self._attach_media_meta(item, local_path))

        if pending_downloads:
            xhs = self.config.xiaohongshu
            profile_dir = self.project_root / xhs.browser_profile
            batch_items = [(it.url, raw_target) for it, _, raw_target in pending_downloads]
            batch_results = download_note_images_batch(
                note.source_url,
                batch_items,
                cookie=cookie,
                profile_dir=profile_dir if profile_dir.exists() else None,
            )
            for item, stem, raw_target in pending_downloads:
                ok = batch_results.get(raw_target, False)
                if ok:
                    if not preserve and item.kind in {"image", "cover"}:
                        target = prepare_image_for_douyin(raw_target)
                    else:
                        target = raw_target
                    updated_media.append(self._attach_media_meta(item, target))
                else:
                    updated_media.append(item.model_copy(update={"local_path": None}))

        note = note.model_copy(update={"media": updated_media})
        return self._ensure_video_cover(note, out_dir, preserve=preserve)

    @staticmethod
    def _attach_media_meta(item: MediaItem, local_path: Path | None) -> MediaItem:
        if not local_path:
            return item.model_copy(update={"local_path": None})
        meta = probe_media(local_path)
        return item.model_copy(
            update={
                "local_path": str(local_path),
                "width": meta.get("width") or item.width,
                "height": meta.get("height") or item.height,
                "size_bytes": meta.get("size_bytes") or item.size_bytes,
            }
        )

    def _ensure_video_cover(
        self, note: NoteRecord, out_dir: Path, *, preserve: bool = True
    ) -> NoteRecord:
        if note.note_type != NoteType.VIDEO:
            return note
        cover_item = next((m for m in note.media if m.kind == "cover"), None)
        if (
            cover_item
            and cover_item.url
            and cover_item.local_path
            and Path(cover_item.local_path).exists()
        ):
            return note
        if cover_item and cover_item.url and not cover_item.local_path:
            self.logger.warning("封面 URL 下载失败，尝试视频截帧: %s", note.note_id)
        elif cover_item and cover_item.local_path and Path(cover_item.local_path).exists():
            return note
        video = next(
            (
                m
                for m in note.media
                if m.kind == "video" and m.local_path and Path(m.local_path).exists()
            ),
            None,
        )
        if not video:
            return note
        cover_raw = out_dir / "cover_frame.jpg"
        if not extract_cover_from_video(Path(video.local_path), cover_raw):
            return note
        if preserve:
            cover_final = cover_raw
        else:
            cover_final = prepare_image_for_douyin(cover_raw, out_dir / "cover.jpg")
        media = [
            self._attach_media_meta(MediaItem(kind="cover", url="", local_path=None), cover_final)
        ]
        media.extend(m for m in note.media if m.kind != "cover")
        self.logger.warning("未拿到小红书 CDN 封面，已从视频截帧: %s", cover_final.name)
        return note.model_copy(update={"media": media})

    def _download_single(
        self,
        item: MediaItem,
        out_dir: Path,
        stem: str | int,
        cookie: str,
        *,
        preserve: bool = True,
        use_browser_download: bool = True,
        referer_url: str = "",
    ) -> Path | None:
        if not item.url:
            return None
        if item.local_path and Path(item.local_path).exists():
            return Path(item.local_path)

        if isinstance(stem, int):
            stem = f"{stem:02d}"
        xhs = self.config.xiaohongshu
        profile_dir = self.project_root / xhs.browser_profile

        if item.kind in {"image", "cover"}:
            allow_pre = "notes_pre_post" in (item.url or "").lower()
            allow_spec = "spectrum/" in (item.url or "").lower()
            if not is_downloadable_xhs_image_url(
                item.url, allow_notes_pre_post=allow_pre, allow_spectrum=allow_spec
            ):
                self.logger.warning("无效图片 URL（评论区/临时路径），已跳过: %s", item.url[:96])
                return None
            ext = _guess_ext(item.url, item.kind)
            raw_target = out_dir / f"{stem}.{ext}"
            ok = download_xhs_image(
                item.url,
                raw_target,
                cookie=cookie,
                profile_dir=profile_dir if use_browser_download and profile_dir.exists() else None,
                referer_url=referer_url,
            )
            if not ok:
                self.logger.error("封面/图片下载失败: %s", item.url[:96])
                return None
            if not preserve and item.kind in {"image", "cover"}:
                target = prepare_image_for_douyin(raw_target)
            else:
                target = raw_target
            return target

        download_url = item.url
        ext = _guess_ext(download_url, item.kind)
        raw_target = out_dir / f"{stem}.{ext}"
        headers = {**DEFAULT_HEADERS}
        if cookie:
            headers["Cookie"] = cookie

        try:
            timeout = 600.0 if item.kind == "video" else 120.0
            with httpx.Client(follow_redirects=True, timeout=timeout) as client:
                resp = client.get(download_url, headers=headers)
                resp.raise_for_status()
                raw_target.write_bytes(resp.content)
            self.logger.info("已下载 %s (%s bytes)", raw_target.name, raw_target.stat().st_size)
            return raw_target
        except Exception as exc:
            self.logger.error("下载失败 %s: %s", item.url[:80], exc)
            return None


def _guess_ext(url: str, kind: str) -> str:
    path = urlparse(url).path.lower()
    for ext in (".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp"):
        if path.endswith(ext):
            return ext.lstrip(".")
    return "mp4" if kind == "video" else "jpg"
