from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from migrate.models import NoteStatus


class PipelineState:
    """记录每条笔记导出/发布状态，支持断点续传。"""

    def __init__(self, path: Path):
        self.path = path
        self._data: dict = {"notes": {}, "updated_at": None}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
            self._migrate_legacy_entries()

    def _migrate_legacy_entries(self) -> None:
        for note_id, entry in self._data.get("notes", {}).items():
            if "exported" in entry and "published_dy" in entry:
                continue
            status = entry.get("status", "")
            entry.setdefault("title", "")
            entry["exported"] = status in {
                NoteStatus.EXPORTED.value,
                NoteStatus.TRANSFORMED.value,
                NoteStatus.UPLOADED.value,
            }
            entry["export_ok"] = entry.get("export_ok", entry["exported"])
            entry["published_dy"] = status == NoteStatus.UPLOADED.value
            entry.setdefault("exported_at", entry.get("updated_at"))
            if entry["published_dy"]:
                entry.setdefault("published_dy_at", entry.get("updated_at"))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data["updated_at"] = datetime.now().isoformat()
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_entry(self, note_id: str) -> dict[str, Any]:
        return dict(self._data.get("notes", {}).get(note_id, {}))

    def get_status(self, note_id: str) -> NoteStatus | None:
        entry = self._data.get("notes", {}).get(note_id)
        if not entry:
            return None
        raw = entry.get("status", "")
        try:
            return NoteStatus(raw)
        except ValueError:
            return None

    def is_uploaded(self, note_id: str) -> bool:
        return self.is_published_dy(note_id)

    def is_published_dy(self, note_id: str) -> bool:
        entry = self._data.get("notes", {}).get(note_id, {})
        return bool(entry.get("published_dy")) or entry.get("status") == NoteStatus.UPLOADED.value

    def is_exported(self, note_id: str) -> bool:
        entry = self._data.get("notes", {}).get(note_id, {})
        return bool(entry.get("exported"))

    def is_export_ok(self, note_id: str) -> bool:
        entry = self._data.get("notes", {}).get(note_id, {})
        return bool(entry.get("export_ok"))

    def should_skip_export(self, note_id: str) -> bool:
        """已完整导出，或已发抖音且导出无误 → 不再抓取小红书。"""
        entry = self._data.get("notes", {}).get(note_id, {})
        if entry.get("published_dy") and entry.get("export_ok"):
            return True
        return bool(entry.get("exported") and entry.get("export_ok"))

    def note_ids_export_ok(self) -> set[str]:
        """导出校验通过 → 全量导出时可跳过。"""
        return {nid for nid in self._data.get("notes", {}) if self.is_export_ok(nid)}

    def note_ids_skip_export(self) -> set[str]:
        return {nid for nid in self._data.get("notes", {}) if self.should_skip_export(nid)}

    def _touch(
        self,
        note_id: str,
        *,
        title: str = "",
        **fields: Any,
    ) -> None:
        entry = self._data.setdefault("notes", {}).setdefault(note_id, {})
        if title:
            entry["title"] = title
        entry.update(fields)
        entry["updated_at"] = datetime.now().isoformat()

    def mark_export_failed(
        self,
        note_id: str,
        error: str,
        *,
        title: str = "",
        phase: str = "",
    ) -> None:
        """记录导出失败及原因（不中断后续笔记）。"""
        self._touch(
            note_id,
            title=title,
            exported=True,
            export_ok=False,
            export_error=error,
            export_error_phase=phase or "unknown",
            exported_at=datetime.now().isoformat(),
            status=NoteStatus.FAILED.value,
            error=error,
        )

    def mark_exported(
        self,
        note_id: str,
        *,
        title: str = "",
        export_ok: bool = True,
        error: str | None = None,
    ) -> None:
        self._touch(
            note_id,
            title=title,
            exported=True,
            export_ok=export_ok,
            exported_at=datetime.now().isoformat(),
            status=NoteStatus.EXPORTED.value if export_ok else NoteStatus.FAILED.value,
            error=error,
            export_error=error if not export_ok else None,
            export_error_phase=None if export_ok else "validate",
        )

    def mark_published_dy(
        self,
        note_id: str,
        *,
        title: str = "",
        draft_url: str | None = None,
    ) -> None:
        self._touch(
            note_id,
            title=title,
            exported=True,
            export_ok=True,
            published_dy=True,
            published_dy_at=datetime.now().isoformat(),
            status=NoteStatus.UPLOADED.value,
            draft_url=draft_url,
            error=None,
        )

    def update(
        self,
        note_id: str,
        status: NoteStatus,
        *,
        error: str | None = None,
        draft_url: str | None = None,
        title: str = "",
    ) -> None:
        fields: dict[str, Any] = {"status": status.value, "error": error}
        if draft_url:
            fields["draft_url"] = draft_url
        if status == NoteStatus.UPLOADED:
            fields["published_dy"] = True
            fields["published_dy_at"] = datetime.now().isoformat()
            fields["exported"] = True
            fields["export_ok"] = True
        elif status == NoteStatus.EXPORTED:
            fields["exported"] = True
            fields.setdefault("export_ok", True)
            fields["exported_at"] = datetime.now().isoformat()
        elif status == NoteStatus.TRANSFORMED:
            fields["exported"] = True
        if title:
            fields["title"] = title
        self._touch(note_id, **fields)

    def all_entries(self) -> dict[str, dict[str, Any]]:
        return dict(self._data.get("notes", {}))
