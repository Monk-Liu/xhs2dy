from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class XhsExportConfig(BaseModel):
    max_notes: int = 0
    note_type: Literal["all", "image", "video"] = "all"
    pick_order: Literal["newest", "oldest"] = "oldest"
    download_media: bool = True
    output_dir: str = "data/exported"
    headless: bool = False
    # 导出阶段保留原始分辨率/格式，不做抖音裁剪（上传前再转换）
    preserve_original: bool = True
    # 每条笔记详情抓取间隔（秒），降低触发风控概率
    note_delay_seconds: float = 5.0
    # 单批最多新导出条数；0=使用 max_notes
    batch_size: int = 10


class XhsVisibilityConfig(BaseModel):
    """小红书创作服务平台：批量修改笔记可见范围。"""

    creator_url: str = "https://creator.xiaohongshu.com"
    note_manager_path: str = "/new/note-manager"
    # 与 www 主站登录态分离（创作平台需单独扫码）
    browser_profile: str = ".playwright/xhs-creator-profile"
    headless: bool = False
    page_delay_seconds: float = 2.0
    # 单次最多处理多少条（0=不限制，按列表翻页直到结束）
    max_notes: int = 0


class XhsConfig(BaseModel):
    profile_url: str = ""
    user_id: str = ""
    cookie: str = ""
    cookie_file: str = "secrets/xhs_cookie.txt"
    browser_profile: str = ".playwright/xhs-profile"
    export: XhsExportConfig = Field(default_factory=XhsExportConfig)
    visibility: XhsVisibilityConfig = Field(default_factory=XhsVisibilityConfig)

    @model_validator(mode="after")
    def validate_source(self) -> XhsConfig:
        if not self.profile_url and not self.user_id:
            # 框架阶段允许为空，运行时再校验
            pass
        return self


class DyUploadConfig(BaseModel):
    # stash=网页端「暂存离开」(在「发布图文」页恢复，不在草稿箱列表)
    # private=立即发布为「仅自己可见」(出现在作品管理)
    # public=立即发布为「公开可见」
    publish_mode: Literal["stash", "private", "public"] = "public"
    save_as_draft: bool = True  # 兼容旧配置；publish_mode 为 stash 且 save_as_draft=false 时等同 private
    interval_seconds: int = 120
    headless: bool = False
    max_uploads: int = 0


class DouyinConfig(BaseModel):
    creator_url: str = "https://creator.douyin.com"
    cookie: str = ""
    cookie_file: str = "secrets/dy_cookie.txt"
    browser_profile: str = ".playwright/dy-profile"
    upload: DyUploadConfig = Field(default_factory=DyUploadConfig)


class TransformConfig(BaseModel):
    max_title_length: int = 30
    max_desc_length: int = 0
    max_tags: int = 5
    output_dir: str = "data/transformed"


class PipelineConfig(BaseModel):
    log_dir: str = "data/logs"
    continue_on_error: bool = True
    skip_uploaded: bool = True
    state_file: str = "data/state.json"


class AppConfig(BaseModel):
    xiaohongshu: XhsConfig = Field(default_factory=XhsConfig)
    douyin: DouyinConfig = Field(default_factory=DouyinConfig)
    transform: TransformConfig = Field(default_factory=TransformConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)

    @classmethod
    def load(cls, path: Path) -> AppConfig:
        if not path.exists():
            raise FileNotFoundError(
                f"配置文件不存在: {path}\n"
                f"请先执行: cp config.example.yaml config.yaml 并填写账号信息"
            )
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)

    def resolve_path(self, relative: str) -> Path:
        return Path(relative).expanduser()


def read_cookie(config_value: str, cookie_file: str, project_root: Path) -> str:
    """优先使用 config 中的 cookie 字符串，否则读取 cookie 文件。"""
    if config_value.strip():
        return config_value.strip()
    file_path = project_root / cookie_file
    if file_path.exists():
        return file_path.read_text(encoding="utf-8").strip()
    return ""
