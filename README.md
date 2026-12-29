# i短剧插件合集 · 自动合并订阅

把多条公开的 i短剧（iDuanJu）插件订阅定时抓取、按 `id` 去重、合并覆盖层，生成一份可直接给 App 使用的 `subscription.json`。**无需人工合并，GitHub Actions 每天自动更新。**

- 订阅地址（本仓库）：
  `https://raw.githubusercontent.com/asd654pyy/iduanju-subscription-auto/main/subscription.json`
- 仓库主页：https://github.com/asd654pyy/iduanju-subscription-auto
- 更新频率：每天 08:00（北京时间），也可在 Actions 页手动触发（`workflow_dispatch`），或推送任意提交自动触发

## 工作方式

```mermaid
flowchart LR
  A[每天 08:00 / 手动触发] --> B[读取 sources.json 公开订阅]
  B --> C[并发抓取 + 单源容错缓存]
  C --> D[规范化 + 相对 manifest 解析]
  D --> E[按 id 去重：高版本优先 / 源优先级兜底]
  E --> F[应用 overrides.json 覆盖层]
  F --> G[校验并写出 subscription.json]
  G --> H{内容有变化?}
  H -- 是 --> I[自动 commit & push]
  H -- 否 --> J[跳过]
```

### 合并规则

1. **来源**：`sources.json` 中默认启用 32 条公开订阅（来自 `9889680-pixel/iduanju-plugins` 的 31 个 `*-subscription.json` + 根 `subscription.json` + `ericto888/iduanju-sources/index.json`）。
2. **去重**：按 `id`（忽略大小写）唯一；版本号按数字段比较（`1.2.10 > 1.2.9`），版本高者胜出；版本相同按 `sources.json` 的 `priority` 数值大者胜出。
3. **覆盖层**：`overrides.json` 中的 `override_sources`（`legend0xzx/iduanju-subscription` 的 `extra-index.json`，自托管且兼容低版本 App）与 `static_entries`（`fixed/` 11 个修复包、根目录 4 个自建插件、独立源条目）**无条件覆盖**同 `id` 条目。
4. **相对路径**：订阅里写相对 `manifest`（如 `91porn.idjplugin`）时，自动按订阅文件所在目录解析为绝对 URL。
5. **容错**：单源失败优先沿用 `cache/` 中最近一次成功快照；失败源数超过 `failure_threshold`（默认 6）时脚本以非零退出，**不会用残缺结果覆盖** `subscription.json`。
6. **镜像回退**：`raw.githubusercontent.com` 抓取失败时自动尝试 jsDelivr 镜像（镜像可能有短暂缓存延迟，仅在 raw 失败时使用）。
7. **Token 过滤**：`manifest` 中含有 `token=`、`api_key=` 等敏感参数的条目会被丢弃，避免把私有 token 地址写进公开仓库。
8. **输出**：仅在内容变化时写入并提交；格式为 `{"name": "...", "plugins": [...], "cms": []}`，`indent=1`。

## 部署到自己的 GitHub 仓库

1. 新建一个**公开** GitHub 仓库，把本目录全部文件推送上去（至少包含 `subscription.json`、`scripts/`、`sources.json`、`overrides.json`、`.github/`）。
2. 仓库 `Settings → Actions → General` 确认 Workflow 权限为 **Read and write permissions**（或已通过 `permissions: contents: write` 授权）。
3. 打开 `Actions → 自动合并 i短剧订阅清单 → Run workflow` 手动跑一次验证。
4. 之后在 i短剧里添加订阅：`https://raw.githubusercontent.com/<你的用户名>/<仓库名>/main/subscription.json`。
5. 想立即拿到最新结果，在 App 订阅页点「刷新订阅」，再对已安装插件逐个「检查更新」。

> 直接在 `legend0xzx/iduanju-subscription` 仓库上启用也可以（有写权限的前提下），但不要把带 token 的订阅地址或私有配置提交进去。

## 目录结构

| 路径 | 说明 |
|---|---|
| `subscription.json` | 自动生成的合并结果（不要手改） |
| `sources.json` | 公开订阅源列表、优先级、开关与全局设置 |
| `overrides.json` | 覆盖层来源、静态覆盖条目、token 过滤规则 |
| `scripts/merge_subscriptions.py` | 合并脚本（仅用 Python 标准库） |
| `tests/test_merge.py` | 单元测试（`python -m unittest discover -s tests -v`） |
| `.github/workflows/auto-merge.yml` | 定时/手动合并工作流 |
| `cache/` | 运行时缓存（已 gitignore，由 Actions Cache 保留） |

## 常用命令

```bash
# 本地合并（默认走 raw，失败自动回退 jsDelivr）
python scripts/merge_subscriptions.py

# 仅统计不写文件
python scripts/merge_subscriptions.py --dry-run --report merge-report.json

# 网络访问 raw 受限时优先走镜像
python scripts/merge_subscriptions.py --prefer-cdn

# 运行测试
python -m unittest discover -s tests -v
```

### 调整源

- 启用/停用某条源：修改 `sources.json` 对应条目的 `"enabled": true/false`。
- 新增源：往 `sources.json` 的 `sources` 数组追加 `{"name": "...", "url": "...", "priority": 20}`。
- 调整同版本仲裁：改 `priority`（越大越优先）。
- 想开启更多插件：把 `hamo-hawk-full-subscription.json` 的 `enabled` 改为 `true`（比默认多约 83 个条目）。

## 注意事项

- 合并只是**刷新目录**，不会自动升级 App 里已安装的插件；需要刷新订阅后手动更新。
- 清单里的插件脚本均由第三方作者仓库托管，随时可能失效或变更；本项目只做清单合并，不对插件内容与站点合规性负责。
- 部分条目 `adult: true` 含成人内容，App 默认隐藏，需自行解锁；请遵守所在地法律法规，仅用于个人学习与技术研究。
- 三条带 token 的订阅未纳入，也不要写入公开仓库。
