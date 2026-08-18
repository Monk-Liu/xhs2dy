# xhs-to-dy-migrator

将**您本人**的小红书笔记备份到本地，并按时间顺序迁移至抖音创作者中心（推荐「仅自己可见」发布）。

> **非官方工具**：与小红书、抖音无任何关联。使用前请阅读 [DISCLAIMER.md](DISCLAIMER.md)。

## 功能

- 导出小红书主页笔记（图文 + 视频），含媒体下载与断点续传
- 合并 `__INITIAL_STATE__` 笔记列表，缓解 Web API 漏抓问题
- 转换为抖音标题/正文/话题格式
- Playwright 自动化上传至抖音创作者中心
- 批量修改小红书笔记可见范围（仅自己可见 / 公开，默认 dry-run）
- `migrate doctor` 环境诊断、`export --dry-run` 预览、`refetch --url` 单链补抓

## 快速开始

```bash
# 国内用户推荐
bash scripts/install-cn.sh

migrate init
# 编辑 config.yaml 填写 xiaohongshu.profile_url

migrate login xhs
migrate login dy
migrate doctor
migrate export --dry-run --all
migrate export --all
migrate transform && migrate upload
```

详细说明：[docs/USAGE.md](docs/USAGE.md) · 故障排查：[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)

## 流水线

```
config.yaml
    │
    ▼
┌─────────────┐    ┌──────────────┐    ┌─────────────┐
│  export     │ ─► │  transform   │ ─► │  upload     │
│  小红书导出  │    │  格式转换     │    │  抖音发布    │
└─────────────┘    └──────────────┘    └─────────────┘
    │                    │                    │
    ▼                    ▼                    ▼
data/exported/     data/transformed/     data/state.json
```

## CLI 命令

| 命令 | 说明 |
|------|------|
| `migrate init` | 初始化 config 与目录 |
| `migrate doctor` | 诊断 Python / Playwright / 登录态 / 磁盘 / 网络 |
| `migrate check` | 检查配置是否完整 |
| `migrate login xhs` / `xhs-creator` / `dy` | 扫码登录（www / 创作平台 / 抖音） |
| `migrate export` | 增量导出（默认每批 10 条） |
| `migrate export --all` | 全量导出剩余笔记 |
| `migrate export --dry-run` | 仅列出待导出 note_id，不下载 |
| `migrate transform` | 格式转换 |
| `migrate upload` | 上传到抖音（`--publish` 可覆盖可见范围） |
| `migrate visibility private\|public` | 批量改小红书笔记权限（默认 dry-run；`--apply` 才执行） |
| `migrate status` | 查看每条笔记状态 |
| `migrate sync-state` | 从 manifest 同步 state |
| `migrate refetch <id> --url <link>` | 单条补抓（可加 `--export-only`） |
| `migrate run` | 一键 export → transform → upload（支持 `--publish`） |

## 配置要点

```yaml
xiaohongshu:
  profile_url: "https://www.xiaohongshu.com/user/profile/<user_id>"
  export:
    pick_order: oldest      # 从最早笔记开始迁移
    batch_size: 10
    note_delay_seconds: 5

douyin:
  upload:
    publish_mode: public   # public | private | stash
    interval_seconds: 120   # 上传间隔
```

**公开发布示例：**

```yaml
douyin:
  upload:
    publish_mode: public
```

或单次覆盖：

```bash
migrate upload --publish public
migrate run --publish private
```

## 平台 UI 改版

选择器外置在 `migrate/selectors/`：

- `douyin.yaml` — 抖音创作者中心按钮与表单
- `xhs.yaml` — 小红书页面与 API 路径

改版后优先修改 YAML，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开发

```bash
pip install -e ".[dev]"
ruff check migrate tests && ruff format migrate tests
pytest
```

## 目录结构

```
├── LICENSE / DISCLAIMER.md
├── config.example.yaml
├── migrate/              # 主程序
│   ├── cli.py
│   ├── doctor.py
│   ├── selectors/        # 页面选择器（UI 改版时修改）
│   ├── exporters/
│   ├── transformers/
│   └── uploaders/
├── samples/              # 脱敏 manifest 样例（可提交）
├── docs/
└── tests/
```

## 注意事项

- 仅迁移**原创**内容；控制频率，避免触发平台风控
- 勿提交 `config.yaml`、`secrets/`、`data/`、`.playwright/`
- 平台随时可能变更，工具不保证长期可用

## License

MIT — 见 [LICENSE](LICENSE)
