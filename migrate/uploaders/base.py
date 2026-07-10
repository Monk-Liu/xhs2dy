from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path

from migrate.config import AppConfig
from migrate.models import Manifest, NoteRecord, UploadResult


class BaseUploader(ABC):
    """内容上传器基类。"""

    def __init__(self, config: AppConfig, project_root: Path):
        self.config = config
        self.project_root = project_root
        self.logger = logging.getLogger(self.__class__.__name__)

    @abstractmethod
    def validate_credentials(self) -> None:
        """运行前校验配置。"""

    @abstractmethod
    async def login(self, *, headless: bool = False) -> None:
        """交互式登录，保存 cookie / browser profile。"""

    @abstractmethod
    async def upload_note(self, note: NoteRecord) -> UploadResult:
        """上传单条笔记到草稿箱。"""

    async def upload_batch(self, manifest: Manifest) -> list[UploadResult]:
        """批量上传 manifest 中的笔记。"""
        results: list[UploadResult] = []
        upload_cfg = self.config.douyin.upload
        max_uploads = upload_cfg.max_uploads

        for i, note in enumerate(manifest.notes):
            if max_uploads > 0 and i >= max_uploads:
                self.logger.info("已达 max_uploads=%d，停止上传", max_uploads)
                break
            try:
                result = await self.upload_note(note)
                results.append(result)
            except Exception as exc:
                self.logger.exception("上传失败 note_id=%s", note.note_id)
                results.append(UploadResult(note_id=note.note_id, success=False, error=str(exc)))
                if not self.config.pipeline.continue_on_error:
                    raise
        return results
