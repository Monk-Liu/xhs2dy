"""Environment and credential diagnostics for migrate doctor."""

from __future__ import annotations

import platform
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from migrate.config import AppConfig, read_cookie
from migrate.selectors_loader import get_list, load_selectors


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    hint: str = ""


@dataclass
class DoctorReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.ok for r in self.results)

    def add(self, name: str, ok: bool, detail: str = "", hint: str = "") -> None:
        self.results.append(CheckResult(name=name, ok=ok, detail=detail, hint=hint))


def run_doctor(config: AppConfig, project_root: Path) -> DoctorReport:
    report = DoctorReport()
    _check_python(report)
    _check_playwright(report)
    _check_config_files(report, project_root)
    _check_xhs_credentials(report, config, project_root)
    _check_dy_credentials(report, config, project_root)
    _check_disk_space(report, project_root, config)
    _check_network(report)
    _check_selectors(report)
    return report


def _check_python(report: DoctorReport) -> None:
    ver = sys.version_info
    ok = ver >= (3, 10)
    report.add(
        "Python 版本",
        ok,
        f"{ver.major}.{ver.minor}.{ver.micro} ({platform.system()} {platform.machine()})",
        "" if ok else "需要 Python 3.10 或更高版本",
    )


def _check_playwright(report: DoctorReport) -> None:
    try:
        import playwright  # noqa: F401
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            path = p.chromium.executable_path
        ok = bool(path and Path(path).exists())
        report.add(
            "Playwright Chromium",
            ok,
            path or "未安装",
            "" if ok else "执行: playwright install chromium",
        )
    except Exception as exc:
        report.add(
            "Playwright Chromium",
            False,
            str(exc),
            "pip install playwright && playwright install chromium",
        )


def _check_config_files(report: DoctorReport, project_root: Path) -> None:
    cfg = project_root / "config.yaml"
    example = project_root / "config.example.yaml"
    report.add(
        "config.yaml",
        cfg.exists(),
        str(cfg) if cfg.exists() else "不存在",
        "migrate init" if not cfg.exists() else "",
    )
    report.add(
        "config.example.yaml",
        example.exists(),
        "模板存在" if example.exists() else "缺失",
    )


def _has_login_artifact(path: Path, cookie: str) -> bool:
    return bool(cookie.strip()) or path.exists()


def _check_xhs_credentials(report: DoctorReport, config: AppConfig, root: Path) -> None:
    xhs = config.xiaohongshu
    profile = root / xhs.browser_profile
    cookie = read_cookie(xhs.cookie, xhs.cookie_file, root)
    cookie_file = root / xhs.cookie_file
    ok = _has_login_artifact(profile, cookie)
    parts = []
    if profile.exists():
        parts.append(f"profile={xhs.browser_profile}")
    if cookie_file.exists():
        parts.append(f"cookie_file={xhs.cookie_file}")
    if xhs.cookie.strip():
        parts.append("config.cookie=已设置")
    report.add(
        "小红书登录态",
        ok,
        "，".join(parts) if parts else "未检测到",
        "migrate login xhs" if not ok else "",
    )
    report.add(
        "小红书 profile_url / user_id",
        bool(xhs.profile_url or xhs.user_id),
        xhs.profile_url or xhs.user_id or "未填写",
        "编辑 config.yaml 填写 xiaohongshu.profile_url",
    )
    creator_profile = root / xhs.visibility.browser_profile
    report.add(
        "小红书创作平台登录态（改权限可选）",
        True,
        f"profile={xhs.visibility.browser_profile}"
        if creator_profile.exists()
        else "未登录（仅 migrate visibility 需要；migrate login xhs-creator）",
        "",
    )


def _check_dy_credentials(report: DoctorReport, config: AppConfig, root: Path) -> None:
    dy = config.douyin
    profile = root / dy.browser_profile
    cookie = read_cookie(dy.cookie, dy.cookie_file, root)
    cookie_file = root / dy.cookie_file
    ok = _has_login_artifact(profile, cookie)
    parts = []
    if profile.exists():
        parts.append(f"profile={dy.browser_profile}")
    if cookie_file.exists():
        parts.append(f"cookie_file={dy.cookie_file}")
    report.add(
        "抖音登录态",
        ok,
        "，".join(parts) if parts else "未检测到",
        "migrate login dy" if not ok else "",
    )


def _check_disk_space(report: DoctorReport, root: Path, config: AppConfig) -> None:
    export_dir = root / config.xiaohongshu.export.output_dir
    export_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(export_dir)
    free_gb = usage.free / (1024**3)
    ok = free_gb >= 1.0
    report.add(
        "磁盘可用空间",
        ok,
        f"{free_gb:.1f} GB 可用（导出目录: {export_dir}）",
        "建议保留至少 1 GB；视频较多时需更大空间" if not ok else "",
    )


def _check_network(report: DoctorReport) -> None:
    probes: list[tuple[str, str, Callable[[httpx.Response], bool]]] = [
        (
            "小红书站点",
            "https://www.xiaohongshu.com",
            lambda r: r.status_code in (200, 301, 302, 403),
        ),
        (
            "抖音创作者中心",
            "https://creator.douyin.com",
            lambda r: r.status_code in (200, 301, 302, 403),
        ),
    ]
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
    }
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True, headers=headers) as client:
            for name, url, validator in probes:
                try:
                    resp = client.get(url)
                    ok = validator(resp)
                    report.add(
                        name,
                        ok,
                        f"HTTP {resp.status_code}",
                        "检查网络/代理/VPN" if not ok else "",
                    )
                except Exception as exc:
                    report.add(name, False, str(exc), "检查网络连接或防火墙")
    except Exception as exc:
        report.add("网络检测", False, str(exc), "安装 httpx 并检查网络")


def _check_selectors(report: DoctorReport) -> None:
    for name in ("douyin", "xhs"):
        data = load_selectors(name)
        ok = bool(data.get("version"))
        report.add(
            f"选择器配置 ({name})",
            ok,
            f"version={data.get('version', '?')}" if ok else "文件缺失或无效",
            f"检查 migrate/selectors/{name}.yaml",
        )
    dy_markers = get_list("douyin", "login_markers")
    report.add(
        "抖音登录页特征词",
        len(dy_markers) >= 1,
        "，".join(dy_markers[:3]) if dy_markers else "未配置",
        "UI 改版时更新 migrate/selectors/douyin.yaml",
    )
