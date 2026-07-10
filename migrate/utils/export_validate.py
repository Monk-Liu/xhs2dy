from __future__ import annotations

from pathlib import Path

from migrate.models import NoteRecord, NoteType


def validate_exported_note(note: NoteRecord, project_root: Path) -> list[str]:
    """校验单条导出是否完整，返回问题列表（空=通过）。"""
    issues: list[str] = []
    root = project_root.resolve()

    if not (note.title or "").strip() and not (note.content or "").strip():
        issues.append("缺少标题和正文")

    if not (note.content or "").strip():
        issues.append("正文为空")

    media_files = []
    has_cover = False
    has_main = False

    for item in note.media:
        if not item.local_path:
            if item.url:
                issues.append(f"媒体未下载到本地: {item.kind}")
            continue
        path = Path(item.local_path)
        if not path.is_absolute():
            path = root / path
        if not path.exists():
            issues.append(f"文件不存在: {item.kind} {path.name}")
            continue
        media_files.append(path)
        if item.kind == "cover":
            has_cover = True
        if item.kind in {"image", "video"}:
            has_main = True

    if not has_main:
        issues.append("缺少图片或视频文件")

    if note.note_type == NoteType.VIDEO and not has_cover:
        issues.append("视频缺少封面文件")

    cover = next((m for m in note.media if m.kind == "cover"), None)
    if cover and cover.local_path:
        path = Path(cover.local_path)
        if not path.is_absolute():
            path = root / path
        if path.exists() and not cover.url:
            issues.append("封面为本地截帧，非小红书 CDN 原封面")

    return issues
