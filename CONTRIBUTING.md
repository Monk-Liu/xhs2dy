# 贡献指南

感谢考虑为本项目贡献代码或文档。

## 开发环境

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
cp config.example.yaml config.yaml
```

## 代码规范

- Python 3.10+
- 提交前运行：`ruff check migrate && ruff format migrate`
- 新功能请附带单元测试（`pytest`），避免在 CI 中依赖真实登录态
- 不要提交 `config.yaml`、`secrets/`、`data/` 中的个人数据

## 提交 Pull Request

1. Fork 仓库并创建特性分支
2. 保持 PR 范围聚焦（一个 PR 解决一类问题）
3. 若修改抖音/小红书页面选择器，请更新 `migrate/selectors/*.yaml` 并在 PR 中说明页面版本或截图
4. 填写 PR 模板中的测试说明

## 报告 UI 改版

抖音创作者中心或小红书 Web 改版时，请使用 Issue 模板 **「平台 UI 改版」**，附上：

- 失败命令与完整报错
- 当前页面 URL
- 截图（可打码个人信息）
- `data/logs/pipeline.log` 相关片段

## 安全

- 切勿在 Issue/PR 中粘贴 Cookie、Token 或真实 note_id 列表
- 发现安全漏洞请私下联系维护者，勿公开披露可利用细节
