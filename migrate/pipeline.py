from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from rich.console import Console
from rich.table import Table

from migrate.config import AppConfig
from migrate.exporters.xiaohongshu import XiaohongshuExporter
from migrate.models import Manifest, NoteRecord, NoteStatus
from migrate.state import PipelineState
from migrate.transformers.xhs_to_dy import XhsToDyTransformer
from migrate.uploaders.douyin import DouyinUploader
from migrate.utils.export_validate import validate_exported_note

console = Console()


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "pipeline.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


class PipelineRunner:
    """导出 → 转换 → 上传 三阶段流水线。"""

    def __init__(self, config: AppConfig, project_root: Path):
        self.config = config
        self.project_root = project_root
        self.state = PipelineState(project_root / config.pipeline.state_file)
        setup_logging(project_root / config.pipeline.log_dir)

    def export_sync(self) -> Manifest:
        return asyncio.run(self.export())

    async def export(
        self, *, limit: int | None = None, full: bool = False, dry_run: bool = False
    ) -> Manifest:
        console.print("[bold cyan]阶段 1：导出小红书笔记[/bold cyan]")
        if dry_run:
            exporter = XiaohongshuExporter(self.config, self.project_root)
            pending = await exporter.preview_pending_async(limit=limit, full=full)
            self._print_dry_run(pending, full=full)
            return Manifest(profile_url=self.config.xiaohongshu.profile_url, notes=[])
        if full:
            skip = self.state.note_ids_export_ok()
            console.print(
                f"  [bold]全量导出模式[/bold]：单浏览器会话，失败仅记录原因；"
                f"跳过已 OK {len(skip)} 条"
            )
        else:
            skip = self.state.note_ids_skip_export()
            if skip:
                console.print(f"  [dim]跳过 {len(skip)} 条已导出/已发抖音笔记[/dim]")
        exporter = XiaohongshuExporter(self.config, self.project_root)
        manifest = await exporter.export_async(limit=limit, full=full)
        if full:
            self._print_export_report()
        elif not manifest.notes:
            console.print("[yellow]本批无新导出[/yellow]")
        else:
            console.print(f"  manifest 共 {len(manifest.notes)} 条")
        return manifest

    def _print_export_report(self) -> None:
        report_path = self.project_root / self.config.pipeline.log_dir / "export_report.json"
        if not report_path.exists():
            return
        import json

        report = json.loads(report_path.read_text(encoding="utf-8"))
        console.print(
            f"\n[bold]全量导出完成[/bold]："
            f"成功 [green]{report.get('success_count', 0)}[/green]，"
            f"失败 [red]{report.get('failed_count', 0)}[/red]"
        )
        failed = report.get("failed") or []
        if failed:
            console.print("\n[bold red]失败列表[/bold red]（详见 data/state.json）")
            table = Table(show_header=True, header_style="bold")
            table.add_column("note_id", style="dim")
            table.add_column("标题", max_width=24)
            table.add_column("阶段")
            table.add_column("原因", max_width=40)
            for item in failed:
                table.add_row(
                    item.get("note_id", "")[:24],
                    (item.get("title") or "")[:24],
                    item.get("phase", ""),
                    (item.get("error") or "")[:40],
                )
            console.print(table)
        console.print(f"\n[dim]报告: {report_path}[/dim]")
        console.print("[dim]执行 migrate status 查看完整状态[/dim]")

    def _print_dry_run(self, pending: list[dict], *, full: bool) -> None:
        mode = "全量" if full else "增量"
        console.print(
            f"  [bold]dry-run（{mode}）[/bold]：主页发现待导出 [cyan]{len(pending)}[/cyan] 条"
        )
        console.print("  [dim]未下载媒体，未写入 manifest[/dim]\n")
        if not pending:
            console.print("[yellow]没有待导出的笔记[/yellow]")
            return
        table = Table(show_header=True, header_style="bold")
        table.add_column("#", justify="right", style="dim")
        table.add_column("note_id", style="dim")
        table.add_column("类型", justify="center")
        table.add_column("标题", max_width=36)
        for idx, item in enumerate(pending, 1):
            table.add_row(
                str(idx),
                item.get("note_id", ""),
                item.get("type", "normal"),
                (item.get("title") or "")[:36],
            )
        console.print(table)
        suffix = " --all" if full else ""
        console.print(f"\n[dim]确认无误后执行: migrate export{suffix}[/dim]")

    def _load_published_cache(self) -> dict[str, NoteRecord]:
        """读取已发布笔记的本地缓存（优先 transformed，其次 exported）。"""
        cache: dict[str, NoteRecord] = {}
        paths = (
            self.project_root / self.config.xiaohongshu.export.output_dir / "manifest.json",
            self.project_root / self.config.transform.output_dir / "manifest.json",
        )
        for path in paths:
            if not path.exists():
                continue
            for note in Manifest.load(path).notes:
                if not self.state.is_uploaded(note.note_id):
                    continue
                prev = cache.get(note.note_id)
                if prev is None or self._note_cache_score(note) > self._note_cache_score(prev):
                    cache[note.note_id] = note
        return cache

    @staticmethod
    def _note_cache_score(note: NoteRecord) -> tuple[int, int, int]:
        local_media = sum(1 for m in note.media if m.local_path)
        return (local_media, len(note.content), len(note.media))

    def _apply_published_cache(
        self, manifest: Manifest, published_cache: dict[str, NoteRecord], *, stage: str
    ) -> Manifest:
        if not self.config.pipeline.skip_uploaded or not published_cache:
            return manifest
        merged: list[NoteRecord] = []
        for note in manifest.notes:
            cached = published_cache.get(note.note_id)
            if cached and self.state.is_uploaded(note.note_id):
                console.print(
                    f"  [dim]跳过已发布({stage}): {note.note_id} — {cached.title[:24]}[/dim]"
                )
                merged.append(cached)
            else:
                merged.append(note)
        return manifest.model_copy(update={"notes": merged})

    def transform(self, manifest: Manifest | None = None) -> Manifest:
        console.print("[bold cyan]阶段 2/3：格式转换（小红书 → 抖音）[/bold cyan]")
        if manifest is None:
            manifest_path = (
                self.project_root / self.config.xiaohongshu.export.output_dir / "manifest.json"
            )
            if not manifest_path.exists():
                raise FileNotFoundError(f"找不到导出 manifest: {manifest_path}，请先执行 export")
            manifest = Manifest.load(manifest_path)

        published_cache = self._load_published_cache()
        manifest = self._apply_published_cache(manifest, published_cache, stage="transform")
        transformer = XhsToDyTransformer(self.config, self.project_root)
        result = transformer.transform(manifest)
        for note in result.notes:
            if self.state.get_status(note.note_id) != NoteStatus.UPLOADED:
                self.state.update(note.note_id, NoteStatus.TRANSFORMED)
        self.state.save()
        return result

    async def upload(self, manifest: Manifest | None = None, *, publish_mode: str | None = None) -> list:
        console.print("[bold cyan]阶段 3/3：上传到抖音[/bold cyan]")
        upload_cfg = self.config.douyin.upload
        mode = publish_mode or upload_cfg.publish_mode
        mode_label = {"public": "公开", "private": "仅自己可见", "stash": "暂存离开"}.get(
            mode, mode
        )
        if publish_mode:
            console.print(f"  [bold]CLI 覆盖发布模式[/bold]: {mode_label} ({mode})")
        else:
            console.print(f"  [dim]发布模式: {mode_label} ({mode})[/dim]")
        if manifest is None:
            manifest_path = self.project_root / self.config.transform.output_dir / "manifest.json"
            if not manifest_path.exists():
                raise FileNotFoundError(f"找不到转换 manifest: {manifest_path}，请先执行 transform")
            manifest = Manifest.load(manifest_path)

        uploader = DouyinUploader(self.config, self.project_root)
        uploader.validate_credentials()

        results = []
        notes_to_upload = []

        for note in manifest.notes:
            if self.config.pipeline.skip_uploaded and self.state.is_uploaded(note.note_id):
                console.print(f"  [dim]跳过已上传: {note.note_id}[/dim]")
                continue
            if not self.state.is_export_ok(note.note_id):
                console.print(
                    f"  [dim]跳过导出未完整: {note.note_id} — {(note.title or '')[:24]}[/dim]"
                )
                continue
            notes_to_upload.append(note)

        for i, note in enumerate(notes_to_upload):
            if upload_cfg.max_uploads > 0 and i >= upload_cfg.max_uploads:
                console.print(f"  [dim]已达 max_uploads={upload_cfg.max_uploads}，本次停止[/dim]")
                break
            console.print(f"  上传 [{i + 1}/{len(notes_to_upload)}] {note.title or note.note_id}")
            result = await uploader.upload_note(note, publish_mode=mode)
            results.append(result)

            if result.success:
                self.state.mark_published_dy(
                    note.note_id, title=note.title, draft_url=result.draft_url
                )
            else:
                self.state.update(note.note_id, NoteStatus.FAILED, error=result.error)
                if not self.config.pipeline.continue_on_error:
                    break
            self.state.save()

            if i < len(notes_to_upload) - 1 and upload_cfg.interval_seconds > 0:
                console.print(f"  [dim]等待 {upload_cfg.interval_seconds}s…[/dim]")
                time.sleep(upload_cfg.interval_seconds)

        return results

    async def refetch_and_upload(
        self,
        note_id: str,
        *,
        source_url: str = "",
        export_only: bool = False,
    ) -> None:
        """重新抓取单条笔记；默认继续 transform + upload。"""
        console.print(f"[bold cyan]重新抓取笔记[/bold cyan] {note_id}")
        if source_url:
            console.print(
                f"  [dim]来源链接: {source_url[:72]}…[/dim]"
                if len(source_url) > 72
                else f"  [dim]来源链接: {source_url}[/dim]"
            )
        self.state.update(note_id, NoteStatus.TRANSFORMED)
        self.state.save()

        exporter = XiaohongshuExporter(self.config, self.project_root)
        record = await exporter.refetch_note_async(note_id, source_url=source_url)
        console.print(
            f"  正文 {len(record.content)} 字，"
            f"封面 {'有' if any(m.kind == 'cover' for m in record.media) else '无'}"
        )

        issues = validate_exported_note(record, self.project_root)
        if issues:
            self.state.mark_export_failed(note_id, "; ".join(issues), title=record.title)
            self.state.save()
            console.print(f"[red]导出校验未通过[/red]: {'; '.join(issues)}")
            return
        self.state.mark_exported(note_id, title=record.title, export_ok=True)
        self.state.save()

        if export_only:
            console.print(f"[green]已导出并更新 manifest[/green]: {record.title}")
            console.print("[dim]上传请执行: migrate transform && migrate upload[/dim]")
            return

        published_cache = self._load_published_cache()
        manifest = Manifest.load(
            self.project_root / self.config.xiaohongshu.export.output_dir / "manifest.json"
        )
        manifest = self._apply_published_cache(manifest, published_cache, stage="export")
        manifest.save(
            self.project_root / self.config.xiaohongshu.export.output_dir / "manifest.json"
        )
        self.state.update(note_id, NoteStatus.EXPORTED)
        self.state.save()

        manifest = self.transform(manifest)
        results = await self.upload(manifest)
        if results and results[0].success:
            console.print(f"[green]重新发布成功[/green]: {record.title}")
        elif results:
            console.print(f"[red]重新发布失败[/red]: {results[0].error}")

    async def run_all(self, *, publish_mode: str | None = None) -> None:
        """一键执行完整流水线。"""
        console.print("[bold green]开始执行完整迁移流水线[/bold green]\n")
        manifest = await self.export()
        if not manifest.notes:
            console.print(
                "[yellow]导出结果为空。[/yellow]\n"
                "请执行 migrate export --dry-run 查看待导出列表，"
                "或检查 config.yaml 中的小红书配置与登录态。"
            )
            return

        manifest = self.transform(manifest)
        results = await self.upload(manifest, publish_mode=publish_mode)
        self._print_summary(manifest, results)

    def _print_summary(self, manifest: Manifest, results: list) -> None:
        table = Table(title="迁移结果")
        table.add_column("note_id", style="dim")
        table.add_column("标题")
        table.add_column("状态")
        table.add_column("备注")

        result_map = {r.note_id: r for r in results}
        for note in manifest.notes:
            r = result_map.get(note.note_id)
            if r is None:
                status = self.state.get_status(note.note_id)
                table.add_row(note.note_id, note.title[:20], str(status or "—"), "已跳过")
            elif r.success:
                table.add_row(
                    note.note_id, note.title[:20], "[green]成功[/green]", r.draft_url or ""
                )
            else:
                table.add_row(note.note_id, note.title[:20], "[red]失败[/red]", r.error or "")

        console.print()
        console.print(table)
