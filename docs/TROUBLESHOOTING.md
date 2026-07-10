# 故障排查

## 诊断命令

```bash
migrate doctor
migrate check
migrate status
```

日志：`data/logs/pipeline.log`、`data/logs/export_report.json`

---

## 小红书导出

### 主页笔记数量少于预期

**现象**：`migrate export --dry-run` 显示的条数少于主页可见笔记。

**原因**：`user_posted` Web API 可能提前返回 `has_more=false`。

**处理**：本工具已合并主页 `__INITIAL_STATE__` 笔记列表。若仍缺失，使用分享链接：

```bash
migrate refetch <note_id> --url "<完整链接>" --export-only
```

### 登录失效 / IP 风控

**现象**：`小红书未登录` 或 `IP存在风险`。

**处理**：

1. `migrate login xhs` 重新扫码
2. 切换网络（如手机热点）
3. 设置 `xiaohongshu.export.headless: false` 便于观察

### 图片下载 403

**现象**：日志中 `HTTP/1.1 403 Forbidden`，部分图片失败。

**处理**：工具会自动尝试浏览器下载。仍失败时对该 note 执行 `migrate refetch`。

### 视频被识别为图文

**现象**：只有 preview 图，无 mp4。

**处理**：

```bash
migrate refetch <note_id> --url "<链接>" --export-only
```

---

## 抖音上传

### 找不到「发布」/「暂存离开」按钮

**原因**：创作者中心 UI 改版。

**处理**：

1. 查看 `data/debug/` 下截图
2. 更新 `migrate/selectors/douyin.yaml`
3. 提交 Issue（模板：平台 UI 改版）

### 视频需设置封面

**现象**：发布失败，提示设置封面。

**处理**：确保导出阶段有 `cover.jpg`；或更新选择器中 `cover` 相关项。

### 上传过快触发限制

**处理**：增大 `douyin.upload.interval_seconds`（建议 ≥ 120）。

---

## 状态不一致

```bash
migrate sync-state    # 根据本地 manifest 校正 state.json
migrate status
```

---

## 提交 Bug 时请附带

- `migrate doctor` 输出
- 执行的完整命令
- `pipeline.log` 相关片段（**勿含 Cookie**）
- 平台与 Python 版本
