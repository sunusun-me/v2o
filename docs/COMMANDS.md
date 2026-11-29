# v2o 命令速查

视频 / GitHub 仓库 → Obsidian 中文知识笔记 + Canvas。

## 日常处理

| 命令 | 作用 |
|---|---|
| `v2o` | 处理剪贴板里的链接（先复制链接，再敲 `v2o`，最省事） |
| `v2o '<URL>' ['<URL>' ...]` | 立即处理。zsh 里链接要加单引号，否则 `?` 和 `&` 会出错 |
| `v2o add ['<URL>'] [关注点]` | 丢进收件箱，不处理；不写链接就取剪贴板 |
| `v2o inbox` | 处理收件箱里所有待办 |
| `v2o status` | 看收件箱待办、网关状态、最近一次运行日志 |

GitHub 仓库链接会自动生成源码解读：总览 + 模块笔记互链 + 架构 Canvas。

## 合集

| 命令 | 作用 |
|---|---|
| `v2o -s '<合集链接>'` | 合集追加：只把新视频放进收件箱，不调模型。再运行 `v2o inbox` 处理 |
| `v2o -s` | 检查博主名录（`V2O_CREATORS`）里的所有链接 |
| `v2o skip --flagged` | 把导入时提示「疑似会员专属」的待办移到 `v2o-skipped.md`，不删除 |
| `v2o skip <链接>` | 跳过指定链接 |
| `v2o unskip <链接>` / `--all` | 从 `v2o-skipped.md` 挪回收件箱（合集标记保留） |

- 首次导入前 10 条，之后只追加新视频。`--limit N` 改数量，`--all` 全部导入。
- `v2o -s` 加 `--skip-flagged`：导入时直接不放进收件箱。
- 会员/受限视频只**提示，不自动跳过**。字段缺失一律当作公开。

## 失败与重试

| 命令 | 作用 |
|---|---|
| `v2o retry ['<URL>']` | 清掉失败标记，让它重新参与处理（不给链接就清全部） |

## 质量与统计

| 命令 | 作用 |
|---|---|
| `v2o outcome [init]` | 结果信号：看写入后的笔记有没有被你修改 / 删除 / 挪动 / 复习。`init` 给已有笔记补基线 |
| `v2o rate <笔记名> good\|bad [备注]` | 手动标记笔记质量 |
| `v2o stats [--days N]` | 运行统计：原因码、成功路径、各阶段耗时、初稿质量漂移（读 `$V2O_CACHE/runs.jsonl`） |
| `v2o canary [report\|rebase]` | 固定 3 条缓存视频各重跑 hy4 两次，与冻结基线比较，发现模型被悄悄换掉 |

- `canary report`：只看结果。
- `canary rebase`：模型 / 提示词 / 质检规则有意改动后，重设基线。

## 发布到 GitHub

| 命令 | 作用 |
|---|---|
| `v2o publish\|-p [--dry-run] [--yes] [-m 说明] [--prune]` | 同步到 GitHub |

流程：临时克隆 → 复制改动 → 敏感信息扫描 → 运行全部测试 → 普通 `push`。

- 测试失败、扫描命中、或有二进制文件时**不推送**。二进制需确认后加 `--allow-binary`。
- **从不强推**。远端被拒绝时只报告原因。
- `--dry-run`：只做到测试为止，不提交不推送。第一次使用先跑这个。
- `--prune`：同时删除远端有、本地没有的文件。默认不删。
- `-m`：指定提交说明。不写则自动生成。

## 调试与运维

| 命令 | 作用 |
|---|---|
| `v2o log [-f]` | 看日志；`-f` 实时跟随，本轮跑完自动退出 |
| `v2o fetch <URL>` | 只抓取 / 克隆（调试用，不调模型） |
| `v2o gateway [start\|stop]` | 查看 hy4 网关（new-api）是否在线。`start` 用 `detached-run` 拉起（请在 Terminal.app 里运行）；`stop` 只停由 `start` 拉起的那个 |
| `v2o schedule on\|off` | 开 / 关每日定时（默认 07:00，见 `config.sh`） |

`inbox`、直接处理、`canary` 开始前都会先查网关。不在线就明确报错暂停，不白抓字幕。

## 全局选项

| 选项 | 作用 |
|---|---|
| `--refresh` | 忽略缓存，重新下载字幕 / 重新克隆仓库 |
| `--force` | 标题或链接重复时仍然处理，另存为 `(2)` |
| `--sleep N` | 每处理一条，等待 N 秒再处理下一条（防 B 站 567 限流）。也可用环境变量 `V2O_SLEEP` |

### 去重

- 直接处理、`add`、`inbox` 和仓库链接都会查重。已有相同标题或链接时提示并跳过。
- 查重范围是 `V2O_DEDUPE_DIR`；未设置时用 `V2O_VAULT`。
- 合集视频只按链接查重。

## 环境变量

以下名字均已对照源码核对（`bin/v2o`、`scripts/*.py`、`tests/*.py`）。

| 变量 | 作用 |
|---|---|
| `V2O_CONFIG` | 配置文件路径，默认 `~/.config/v2o/config.sh` |
| `V2O_VAULT` | Obsidian vault 路径（查重默认范围） |
| `V2O_DEDUPE_DIR` | 查重目录，优先于 `V2O_VAULT` |
| `V2O_INBOX` | 收件箱文件 |
| `V2O_CREATORS` | 博主名录（`v2o -s` 检查的链接） |
| `V2O_SERIES_STATE` | 合集状态文件，默认 `~/.config/v2o/series.json` |
| `V2O_CACHE` | 缓存与运行日志目录（`runs.jsonl` 在此） |
| `V2O_SLEEP` | 每条之间的等待秒数 |
| `V2O_FORCE` | 等同 `--force` |
| `V2O_COOKIES_BROWSER` | 登录浏览器，用于会员 / 私享视频 |
| `V2O_COOKIES_FILE` | Netscape 格式的 cookie 文件（B 站 SESSDATA 从这里读） |
| `V2O_ENGINE` | 起草引擎，默认 `hy4`；设为 `claude` 切换兜底 |
| `V2O_MODEL` | 起草模型名 |
| `V2O_GATEWAY_DIR` | hy4 网关目录 |
| `V2O_PUBLISH_REPO` / `V2O_PUBLISH_BRANCH` | `publish` 的仓库与分支（默认 sunusun-me/v2o、main） |
| `V2O_PUBLISH_EXCLUDE` | `publish` 额外跳过的文件名，逗号分隔 |

`V2O_LLM_*`（密钥、地址、推理模式等）属于模型接入细节，密钥请放在 `V2O_LLM_KEY_FILE` 指向的文件里，不要写进文档或仓库。

## 常见用法

```bash
v2o                                  # 处理剪贴板链接
v2o -s 'https://…/合集'              # 追加合集新视频
v2o inbox                            # 处理收件箱
v2o skip --flagged                   # 跳过疑似会员专属视频
v2o retry                            # 失败项重新来过
v2o publish --dry-run                # 发布前先试跑
v2o -p -m "说明"                     # 发布
```
