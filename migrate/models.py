from __future__ import annotations

from datetime import datetime
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field


class NoteType(str, Enum):
    IMAGE = "image"
    VIDEO = "video"
    UNKNOWN = "unknown"


class NoteStatus(str, Enum):
    EXPORTED = "exported"
    TRANSFORMED = "transformed"
    UPLOADED = "uploaded"
    FAILED = "failed"
    SKIPPED = "skipped"


class MediaItem(BaseModel):
    url: str = ""
    local_path: str | None = None
    kind: str = "image"  # image | video | cover
    width: int | None = None
    height: int | None = None
    size_bytes: int | None = None


class NoteRecord(BaseModel):
    """平台无关的中间笔记格式。"""

    note_id: str
    source_url: str = ""
    note_type: NoteType = NoteType.UNKNOWN
    title: str = ""
    content: str = ""
    tags: list[str] = Field(default_factory=list)
    media: list[MediaItem] = Field(default_factory=list)
    published_at: datetime | None = None
    status: NoteStatus = NoteStatus.EXPORTED
    error: str | None = None
    extra: dict = Field(default_factory=dict)


class Manifest(BaseModel):
    """一次导出的笔记集合。"""

    version: str = "1.0"
    source: str = "xiaohongshu"
    profile_url: str = ""
    exported_at: datetime = Field(default_factory=datetime.now)
    notes: list[NoteRecord] = Field(default_factory=list)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            self.model_dump_json(indent=2, exclude_none=True),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path) -> Manifest:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


class UploadResult(BaseModel):
    note_id: str
    success: bool
    draft_url: str | None = None
    error: str | None = None
