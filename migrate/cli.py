from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import typer
from rich.console import Console

from migrate.config import AppConfig
from migrate.doctor import run_doctor
from migrate.pipeline import PipelineRunner

app = typer.Typer(
    name="migrate",
    help="小红书 → 抖音 内容备份与迁移 CLI（非官方工具，详见 DISCLAIMER.md）",
    no_args_is_help=True,
)
console = Console()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config.yaml"


def _load_config(config_path: Path) -> AppConfig:
    return AppConfig.load(config_path)


def _resolve_config(config: Path | None) -> Path:
    path = config or DEFAULT_CONFIG
    if not path.exists():
        console.print(f"[red]找不到配置文件: {path}[/red]")
        console.print("请先执行: [bold]migrate init[/bold]")
        raise typer.Exit(1)
    return path


def _parse_publish_mode(value: str | None) -> str | None:
    if value is None:
        return None
    mode = value.strip().lower()
    if mode in ("public", "private", "stash"):
        return mode
    raise typer.BadParameter("publish 可选: public（公开）, private（仅自己可见）, stash（暂存离开）")


@app.command()
def init() -> None:
    """初始化项目：复制 config.example.yaml → config.yaml，创建目录。"""
    example = PROJECT_ROOT / "config.example.yaml"
    target = PROJECT_ROOT / "config.yaml"

    if target.exists():
        console.print("[yellow]config.yaml 已存在，跳过复制[/yellow]")
    else:
        shutil.copy(example, target)
        console.print("[green]已创建 config.yaml[/green]，请编辑并填写小红书/抖音信息")

    for d in ["secrets", "data/exported", "data/transformed", "data/logs", ".playwright"]:
        (PROJECT_ROOT / d).mkdir(parents=True, exist_ok=True)

    readme_hint = PROJECT_ROOT / "secrets" / ".gitkeep"
    readme_hint.touch(exist_ok=True)
    console.print("\n下一步:")
    console.print("  1. 编辑 [bold]config.yaml[/bold] 填写账号信息")
    console.print("  2. [bold]migrate login xhs[/bold] 登录小红书（导出）")
    console.print("  3. [bold]migrate login dy[/bold]  登录抖音创作者中心")
    console.print("  4. [bold]migrate export[/bold]     分批导出小红书（默认每批 10 条）")
    console.print("  5. [bold]migrate upload[/bold]    按时间顺序逐批发布到抖音")
    console.print(
        "  （可选）[bold]migrate login xhs-creator[/bold] + "
        "[bold]migrate visibility private[/bold] 批量改小红书可见范围"
    )


@app.command()
def doctor(
    config: Path = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """诊断运行环境：Python、Playwright、登录态、磁盘、网络、选择器配置。"""
    from rich.table import Table

    cfg_path = config or DEFAULT_CONFIG
    cfg = _load_config(cfg_path) if cfg_path.exists() else None
    if cfg is None:
        console.print(f"[yellow]未找到 {cfg_path}，仅检查通用环境[/yellow]\n")
        from migrate.config import AppConfig

        cfg = AppConfig()

    report = run_doctor(cfg, PROJECT_ROOT)
    table = Table(title="migrate doctor", show_header=True, header_style="bold")
    table.add_column("检查项")
    table.add_column("状态", justify="center")
    table.add_column("详情", max_width=48)
    table.add_column("建议", max_width=36, style="dim")

    for item in report.results:
        status = "[green]通过[/green]" if item.ok else "[red]失败[/red]"
        table.add_row(item.name, status, item.detail[:48], item.hint[:36])

    console.print(table)
    if report.passed:
        console.print("\n[green]所有检查通过，可尝试 migrate export --dry-run[/green]")
    else:
        console.print("\n[yellow]请根据上表建议修复后重试[/yellow]")
        raise typer.Exit(1)


@app.command()
def check(
    config: Path = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """检查 config.yaml 配置是否完整。"""
    cfg_path = _resolve_config(config)
    cfg = _load_config(cfg_path)

    checks = [
        (
            "小红书 profile_url 或 user_id",
            bool(cfg.xiaohongshu.profile_url or cfg.xiaohongshu.user_id),
        ),
        (
            "小红书登录态",
            bool(
                cfg.xiaohongshu.cookie
                or (PROJECT_ROOT / cfg.xiaohongshu.cookie_file).exists()
                or (PROJECT_ROOT / cfg.xiaohongshu.browser_profile).exists()
            ),
        ),
        (
            "抖音登录态",
            bool(
                cfg.douyin.cookie
                or (PROJECT_ROOT / cfg.douyin.cookie_file).exists()
                or (PROJECT_ROOT / cfg.douyin.browser_profile).exists()
            ),
        ),
    ]

    console.print("[bold]配置检查[/bold]\n")
    all_ok = True
    for label, ok in checks:
        status = "[green]✓[/green]" if ok else "[red]✗[/red]"
        console.print(f"  {status} {label}")
        if not ok:
            all_ok = False

    if all_ok:
        console.print("\n[green]配置就绪，可执行 migrate run[/green]")
    else:
        console.print("\n[yellow]请补全上述缺失项后再运行[/yellow]")
        raise typer.Exit(1)


@app.command("login")
def login_cmd(
    platform: str = typer.Argument(..., help="平台: dy / xhs / xhs-creator"),
    headless: bool = typer.Option(False, "--headless", help="无头模式（首次登录请关闭）"),
    config: Path = typer.Option(None, "--config", "-c"),
) -> None:
    """交互式登录，保存浏览器登录态。"""
    cfg_path = _resolve_config(config)
    cfg = _load_config(cfg_path)

    if platform in ("dy", "douyin"):
        from migrate.uploaders.douyin import DouyinUploader

        uploader = DouyinUploader(cfg, PROJECT_ROOT)
        asyncio.run(uploader.login(headless=headless))
    elif platform in ("xhs", "xiaohongshu"):
        from migrate.exporters.xiaohongshu import XiaohongshuExporter

        exporter = XiaohongshuExporter(cfg, PROJECT_ROOT)
        asyncio.run(exporter.login(headless=headless))
        console.print("[green]小红书登录态已保存[/green]")
    elif platform in ("xhs-creator", "creator", "xhs_creator"):
        from migrate.browser.xhs_visibility import login_creator_interactive

        vis = cfg.xiaohongshu.visibility
        asyncio.run(
            login_creator_interactive(
                PROJECT_ROOT / vis.browser_profile,
                creator_url=vis.creator_url,
                headless=headless,
            )
        )
        console.print("[green]小红书创作服务平台登录态已保存[/green]")
    else:
        console.print(
            f"[red]未知平台: {platform}，支持 dy / xhs / xhs-creator[/red]"
        )
        raise typer.Exit(1)


def _parse_visibility_mode(value: str) -> str:
    mode = value.strip().lower()
    aliases = {
        "private": "private",
        "仅自己可见": "private",
        "self": "private",
        "public": "public",
        "公开": "public",
    }
    if mode not in aliases:
        raise typer.BadParameter("mode 可选: private（仅自己可见）| public（公开）")
    return aliases[mode]


@app.command("visibility")
def visibility_cmd(
    mode: str = typer.Argument(..., help="目标可见范围: private | public"),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--apply",
        help="默认预览不改权限；加 --apply 才真正批量修改",
    ),
    limit: int = typer.Option(
        None,
        "--limit",
        "-n",
        help="最多处理条数（默认 config.xiaohongshu.visibility.max_notes）",
    ),
    config: Path = typer.Option(None, "--config", "-c"),
) -> None:
    """批量修改小红书笔记可见范围（创作服务平台笔记管理）。

    默认 --dry-run 只列出将处理的笔记，不改权限。确认后使用 --apply。
    """
    from rich.table import Table

    from migrate.browser.xhs_visibility import batch_set_visibility, visibility_label

    cfg_path = _resolve_config(config)
    cfg = _load_config(cfg_path)
    vis = cfg.xiaohongshu.visibility
    parsed = _parse_visibility_mode(mode)
    max_notes = vis.max_notes if limit is None else limit
    label = visibility_label(parsed)  # type: ignore[arg-type]

    console.print(
        f"[bold cyan]小红书笔记可见范围[/bold cyan] → {label}"
        + (" [yellow](dry-run)[/yellow]" if dry_run else " [red](将实际修改)[/red]")
    )
    if not dry_run:
        console.print(
            "[yellow]将在创作服务平台批量修改权限；请确认账号正确后再继续。[/yellow]"
        )

    result = asyncio.run(
        batch_set_visibility(
            PROJECT_ROOT / vis.browser_profile,
            mode=parsed,  # type: ignore[arg-type]
            creator_url=vis.creator_url,
            note_manager_path=vis.note_manager_path,
            headless=vis.headless,
            dry_run=dry_run,
            max_notes=max_notes,
            page_delay_seconds=vis.page_delay_seconds,
        )
    )

    table = Table(title="可见范围变更" + ("预览" if dry_run else "结果"))
    table.add_column("#", style="dim")
    table.add_column("标题")
    for i, title in enumerate(result.note_titles, 1):
        table.add_row(str(i), title)
    if result.note_titles:
        console.print(table)

    console.print(
        f"页数 {result.pages_visited} · 识别 {result.notes_seen} 条"
        + (f" · 已修改约 {result.notes_changed} 条" if not dry_run else "")
    )
    for err in result.errors:
        console.print(f"[red]{err}[/red]")
    if result.errors:
        raise typer.Exit(1)
    if dry_run:
        console.print(
            f"[dim]确认无误后执行: migrate visibility {parsed} --apply"
            + (f" -n {max_notes}" if max_notes else "")
            + "[/dim]"
        )
    else:
        console.print(f"[green]已请求将可见范围设为「{label}」[/green]")


@app.command()
def status(
    config: Path = typer.Option(None, "--config", "-c"),
) -> None:
    """查看每条笔记的导出/发布状态。"""
    from rich.table import Table

    from migrate.models import Manifest
    from migrate.state import PipelineState
    from migrate.utils.export_validate import validate_exported_note

    cfg_path = _resolve_config(config)
    cfg = _load_config(cfg_path)
    state = PipelineState(PROJECT_ROOT / cfg.pipeline.state_file)

    title_map: dict[str, str] = {}
    note_meta: dict[str, dict] = {}
    export_manifest = PROJECT_ROOT / cfg.xiaohongshu.export.output_dir / "manifest.json"
    if export_manifest.exists():
        for note in Manifest.load(export_manifest).notes:
            title_map.setdefault(note.note_id, note.title)
            issues = validate_exported_note(note, PROJECT_ROOT)
            cover = next((m for m in note.media if m.kind == "cover"), None)
            main = [m for m in note.media if m.kind in {"image", "video"}]
            dims = ""
            if main and main[0].width and main[0].height:
                dims = f"{main[0].width}×{main[0].height}"
            note_meta[note.note_id] = {
                "type": note.note_type.value,
                "content_len": len(note.content or ""),
                "media_count": len(main),
                "cover": "CDN" if cover and cover.url else ("本地" if cover else "—"),
                "dims": dims,
                "issues": issues,
            }

    table = Table(title="笔记状态 (data/state.json)")
    table.add_column("note_id", style="dim", max_width=26)
    table.add_column("标题", max_width=22)
    table.add_column("类型", justify="center")
    table.add_column("已导出", justify="center")
    table.add_column("导出OK", justify="center")
    table.add_column("已发抖音", justify="center")
    table.add_column("正文", justify="right")
    table.add_column("媒体/分辨率")
    table.add_column("备注", max_width=30)

    entries = state.all_entries()
    if not entries:
        console.print("[yellow]暂无状态记录。执行 migrate export 或 migrate sync-state[/yellow]")
        return

    def yn(val: bool) -> str:
        return "[green]是[/green]" if val else "[dim]否[/dim]"

    rows = []
    for note_id, entry in entries.items():
        if note_id.startswith("demo"):
            continue
        meta = note_meta.get(note_id, {})
        title = (entry.get("title") or title_map.get(note_id) or "")[:22]
        exported = bool(entry.get("exported"))
        export_ok = bool(entry.get("export_ok"))
        published = bool(entry.get("published_dy"))
        remark = entry.get("error") or ""
        if meta.get("issues") and not export_ok:
            remark = (remark + "; " if remark else "") + "; ".join(meta["issues"][:2])
        if published and export_ok:
            remark = "已完成，跳过"
        rows.append(
            (
                note_id,
                title,
                meta.get("type", "—"),
                exported,
                export_ok,
                published,
                str(meta.get("content_len", "—")),
                f"{meta.get('media_count', '—')} {meta.get('dims', '')}".strip(),
                remark[:30],
            )
        )

    for row in sorted(rows, key=lambda r: r[0]):
        table.add_row(
            row[0],
            row[1],
            row[2],
            yn(row[3]),
            yn(row[4]),
            yn(row[5]),
            row[6],
            row[7],
            row[8],
        )

    console.print(table)
    skip = state.note_ids_skip_export()
    console.print(f"\n[dim]状态文件: {cfg.pipeline.state_file} | 导出跳过: {len(skip)} 条[/dim]")


@app.command()
def refetch(
    note_id: str = typer.Argument(..., help="要重新抓取的 note_id"),
    url: str = typer.Option("", "--url", help="笔记分享链接（API 未列出时必填）"),
    export_only: bool = typer.Option(
        False,
        "--export-only",
        help="仅重新导出到 manifest，不上传抖音",
    ),
    config: Path = typer.Option(None, "--config", "-c"),
) -> None:
    """重新抓取单条笔记；默认继续 transform + upload。"""
    cfg_path = _resolve_config(config)
    runner = PipelineRunner(_load_config(cfg_path), PROJECT_ROOT)
    asyncio.run(runner.refetch_and_upload(note_id, source_url=url, export_only=export_only))


@app.command("sync-state")
def sync_state_cmd(
    config: Path = typer.Option(None, "--config", "-c"),
) -> None:
    """根据本地 manifest 同步导出/发布状态（不访问小红书）。"""
    from migrate.models import Manifest, NoteStatus
    from migrate.state import PipelineState
    from migrate.utils.export_validate import validate_exported_note

    cfg_path = _resolve_config(config)
    cfg = _load_config(cfg_path)
    state = PipelineState(PROJECT_ROOT / cfg.pipeline.state_file)
    export_path = PROJECT_ROOT / cfg.xiaohongshu.export.output_dir / "manifest.json"

    if not export_path.exists():
        console.print("[red]找不到导出 manifest，请先 export 或保留已有 data/exported[/red]")
        raise typer.Exit(1)

    manifest = Manifest.load(export_path)
    for note in manifest.notes:
        issues = validate_exported_note(note, PROJECT_ROOT)
        export_ok = not issues
        entry = state.get_entry(note.note_id)
        published = entry.get("published_dy") or entry.get("status") == NoteStatus.UPLOADED.value
        state.mark_exported(
            note.note_id,
            title=note.title,
            export_ok=export_ok,
            error="; ".join(issues) if issues else None,
        )
        if published:
            state._touch(
                note.note_id,
                title=note.title,
                published_dy=True,
                status=NoteStatus.UPLOADED.value,
                draft_url=entry.get("draft_url"),
            )
            if not export_ok:
                state._touch(
                    note.note_id,
                    export_ok=False,
                    error="; ".join(issues),
                )
    state.save()
    console.print(f"[green]已同步 {len(manifest.notes)} 条笔记状态[/green]")
    console.print("执行 [bold]migrate status[/bold] 查看详情")


@app.command()
def export(
    config: Path = typer.Option(None, "--config", "-c"),
    limit: int | None = typer.Option(
        None,
        "--limit",
        "-n",
        help="本批最多新导出条数（默认 config.export.batch_size=10）",
    ),
    all_notes: bool = typer.Option(
        False,
        "--all",
        help="全量导出：按时间顺序导出全部剩余笔记，失败仅记录原因",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="仅列出将要导出的 note_id，不下载媒体",
    ),
) -> None:
    """导出小红书笔记到本地（按时间顺序，增量批次）。"""
    cfg_path = _resolve_config(config)
    runner = PipelineRunner(_load_config(cfg_path), PROJECT_ROOT)
    batch_limit = 0 if all_notes else limit
    asyncio.run(runner.export(limit=batch_limit, full=all_notes, dry_run=dry_run))


@app.command()
def transform(
    config: Path = typer.Option(None, "--config", "-c"),
) -> None:
    """仅执行阶段 2：格式转换。"""
    cfg_path = _resolve_config(config)
    runner = PipelineRunner(_load_config(cfg_path), PROJECT_ROOT)
    runner.transform()


@app.command()
def upload(
    config: Path = typer.Option(None, "--config", "-c"),
    publish: str | None = typer.Option(
        None,
        "--publish",
        help="覆盖 config：public（公开）| private（仅自己可见）| stash（暂存离开）",
    ),
) -> None:
    """上传至抖音（可见范围由 publish_mode / --publish 控制）。"""
    cfg_path = _resolve_config(config)
    runner = PipelineRunner(_load_config(cfg_path), PROJECT_ROOT)
    asyncio.run(runner.upload(publish_mode=_parse_publish_mode(publish)))


@app.command()
def run(
    config: Path = typer.Option(None, "--config", "-c"),
    publish: str | None = typer.Option(
        None,
        "--publish",
        help="覆盖 config：public | private | stash",
    ),
) -> None:
    """一键执行完整流水线：导出 → 转换 → 上传。"""
    cfg_path = _resolve_config(config)
    runner = PipelineRunner(_load_config(cfg_path), PROJECT_ROOT)
    asyncio.run(runner.run_all(publish_mode=_parse_publish_mode(publish)))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
