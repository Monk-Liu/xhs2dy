# 使用指南

## 安装

### 国内网络（推荐）

```bash
bash scripts/install-cn.sh
```

或手动指定镜像：

```bash
pip install -e ".[dev]" \
  -i https://mirrors.aliyun.com/pypi/simple/ \
  --trusted-host mirrors.aliyun.com
playwright install chromium
```

更多镜像见项目根目录 `pip.conf.example`。

### 标准安装

```bash
git clone <repo-url> xhs-to-dy-migrator
cd xhs-to-dy-migrator
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
playwright install chromium
migrate init
```

## 配置

编辑 `config.yaml`：

```yaml
xiaohongshu:
  profile_url: "https://www.xiaohongshu.com/user/profile/你的user_id"

douyin:
  upload:
    publish_mode: "public"   # public | private | stash
    interval_seconds: 120
```

| `publish_mode` | 行为 |
|----------------|------|
| `private` | 立即发布，**仅自己可见** |
| `public` | 立即发布，**公开可见**（默认） |
| `stash` | 暂存离开，下次在发布页继续编辑 |

单次覆盖（不改 config）：

```bash
migrate upload --publish public
migrate run --publish private
```

## 登录

```bash
migrate login xhs           # 小红书 www 扫码（导出用）
migrate login xhs-creator   # 小红书创作服务平台（批量改权限用）
migrate login dy            # 抖音创作者中心扫码
```

登录态保存在 `.playwright/` 与 `secrets/`，**不要提交到 Git**。

www 主站与创作服务平台登录态相互独立：导出用 `xhs`，批量改笔记权限用 `xhs-creator`。

## 推荐工作流

```bash
migrate doctor                  # 环境诊断
migrate export --dry-run --all  # 预览待导出列表
migrate export --all            # 全量导出剩余笔记
migrate status                  # 查看每条状态
migrate transform               # 转换为抖音格式
migrate upload                  # 上传到抖音
```

### 增量导出（默认）

```bash
migrate export          # 每批 10 条（config.export.batch_size）
migrate export -n 5     # 本批最多 5 条
```

### 单条补抓（API 未列出时）

```bash
migrate refetch <note_id> --url "https://www.xiaohongshu.com/explore/..." --export-only
migrate transform && migrate upload
```

### 批量修改小红书笔记可见范围

在创作服务平台「笔记管理」中批量设为仅自己可见或公开。默认 **dry-run**（只预览，不改权限）：

```bash
migrate login xhs-creator
migrate visibility private          # 预览：将改为「仅自己可见」
migrate visibility public           # 预览：将改为「公开」
migrate visibility private --apply  # 真正执行
migrate visibility private --apply -n 20   # 最多处理 20 条
```

页面改版时修改 `migrate/selectors/xhs.yaml` 中的 `visibility` 段。

## 数据目录

| 路径 | 说明 |
|------|------|
| `data/exported/manifest.json` | 导出清单 + 媒体本地路径 |
| `data/transformed/manifest.json` | 抖音适配后的清单 |
| `data/state.json` | 断点续传状态 |
| `data/logs/` | 运行日志与 export_report |

## 样例数据

`samples/exported_manifest.json` 为脱敏示例，可用于了解 manifest 结构：

```bash
mkdir -p data/exported
cp samples/exported_manifest.json data/exported/manifest.json
migrate transform
```

## 平台选择器

页面改版时优先修改：

- `migrate/selectors/douyin.yaml` — 抖音创作者中心
- `migrate/selectors/xhs.yaml` — 小红书 Web / 创作平台（含 `visibility` 批量改权限）

修改后执行 `migrate doctor` 确认文件可读。

## 合规

使用前请阅读 [DISCLAIMER.md](../DISCLAIMER.md)。仅迁移**本人原创**内容。
