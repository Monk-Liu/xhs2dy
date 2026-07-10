from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path

from migrate.config import AppConfig
from migrate.models import Manifest


class BaseExporter(ABC):
    """内容导出器基类。"""

    def __init__(self, config: AppConfig, project_root: Path):
        self.config = config
        self.project_root = project_root
        self.logger = logging.getLogger(self.__class__.__name__)

    @abstractmethod
    def validate_credentials(self) -> None:
        """运行前校验配置是否完整。"""

    @abstractmethod
    def export(self) -> Manifest:
        """执行导出，返回 manifest。"""

    def output_path(self) -> Path:
        out_dir = self.project_root / self.config.xiaohongshu.export.output_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        return out_dir / "manifest.json"
