from __future__ import annotations

import re
from pathlib import Path

from migrate.config import AppConfig, TransformConfig
from migrate.models import Manifest, NoteRecord, NoteStatus, NoteType


class XhsToDyTransformer:
    """将小红书笔记格式转换为抖音发布格式。"""

    def __init__(self, config: AppConfig, project_root: Path):
        self.config = config
        self.project_root = project_root
        self.transform_cfg = config.transform

    def transform(self, manifest: Manifest) -> Manifest:
        transformed_notes = [self._transform_note(n) for n in manifest.notes]
        result = manifest.model_copy(update={"notes": transformed_notes, "source": "douyin-ready"})
        out_dir = self.project_root / self.transform_cfg.output_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "manifest.json"
        result.save(out_path)
        return result

    def _transform_note(self, note: NoteRecord) -> NoteRecord:
        cfg = self.transform_cfg
        title = self._truncate(
            note.title or self._title_from_content(note.content), cfg.max_title_length
        )
        content = self._transform_content(note.content, cfg)
        tags = self._transform_tags(note.tags, cfg.max_tags)

        dy_type = note.note_type
        if dy_type == NoteType.UNKNOWN:
            dy_type = (
                NoteType.VIDEO if any(m.kind == "video" for m in note.media) else NoteType.IMAGE
            )

        return note.model_copy(
            update={
                "title": title,
                "content": content,
                "tags": tags,
                "note_type": dy_type,
                "status": NoteStatus.TRANSFORMED,
                "extra": {
                    **note.extra,
                    "dy_title": title,
                    "dy_desc": content,
                    "dy_tags": tags,
                },
            }
        )

    def _title_from_content(self, content: str) -> str:
        first_line = content.strip().split("\n", 1)[0]
        return re.sub(r"#\S+", "", first_line).strip()

    def _truncate(self, text: str, max_len: int) -> str:
        text = text.strip()
        if max_len <= 0 or len(text) <= max_len:
            return text
        return text[: max_len - 1] + "…"

    def _transform_content(self, content: str, cfg: TransformConfig) -> str:
        # 去掉 #话题（话题单独通过 tags 字段传递）
        cleaned = re.sub(r"#\S+", "", content).strip()
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        if cfg.max_desc_length > 0 and len(cleaned) > cfg.max_desc_length:
            cleaned = cleaned[: cfg.max_desc_length - 1] + "…"
        return cleaned

    def _transform_tags(self, tags: list[str], max_tags: int) -> list[str]:
        normalized = []
        for tag in tags:
            tag = tag.lstrip("#").strip()
            if tag and tag not in normalized:
                normalized.append(tag)
        if max_tags > 0:
            normalized = normalized[:max_tags]
        return normalized
