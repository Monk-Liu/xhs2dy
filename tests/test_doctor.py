from pathlib import Path

from migrate.config import AppConfig
from migrate.doctor import run_doctor


def test_doctor_runs_without_config(tmp_path: Path):
    report = run_doctor(AppConfig(), tmp_path)
    names = [r.name for r in report.results]
    assert "Python 版本" in names
    assert "选择器配置 (douyin)" in names
