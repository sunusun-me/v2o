# v2o — 视频 / GitHub 仓库 → Obsidian 知识笔记 + Canvas

把 YouTube / B 站视频（或 GitHub 仓库）提炼成中文 Obsidian 笔记：frontmatter、callout、`[[双链]]`、可点击的时间戳，外加一张配套的 Canvas。

分工原则：**脚本做确定性的事**（抓字幕、查重、质检、校验、Canvas 布局、写入），**模型只写两个文件**（`note.md`、`canvas_spec.json`）。起草走网关上的免费模型链（`V2O_LLM_MODELS`，失效自动降级换下一个；`hy4` 是这条起草引擎的名字），Claude 只做兜底。

## Quickstart

1. **依赖**：macOS 或 Linux，`python3` ≥ 3.9、`yt-dlp`、`ffmpeg`、`rg`（ripgrep）；兜底要用 Claude 时装 [Claude Code](https://docs.claude.com/en/docs/claude-code)（`claude` 命令）。
2. **放进 PATH**：`ln -s "$PWD/bin/v2o" ~/.local/bin/v2o`（或把 `bin/` 加进 PATH）。
3. **最小配置** `~/.config/v2o/config.sh`：
   ```bash
   export V2O_VAULT="$HOME/Documents/Obsidian"          # 笔记写到哪个 vault
   export V2O_LLM_BASE="http://127.0.0.1:3002/v1"       # 任意 OpenAI 兼容网关（new-api / one-api / OpenRouter 等）
   export V2O_LLM_MODELS="模型A,模型B"                   # 起草用的模型链，按优先级
   # 不用网关、只用 Claude：export V2O_ENGINE=claude
   ```
   网关 key 写进 `~/.config/v2o/llm.key`（一行）。
4. **先验证抓取**：`v2o fetch '<URL>'`——只下载字幕、不调模型；成功会打印工作目录。
5. **跑一条**：`v2o '<URL>'`。同一时间只运行一个 v2o（自带锁）。

全部开关、退出码与故障处理见 [references/operations.md](references/operations.md)。

## 用法

```bash
v2o                         # 处理剪贴板里的链接
v2o '<URL>' ['<URL>' …]     # 立即处理（zsh 里链接要加单引号）
v2o add '<URL>' [关注点]    # 放进收件箱
v2o inbox                   # 处理收件箱里所有待办
v2o -s '<合集链接>'          # 合集追加：只把新视频放进收件箱
v2o status                  # 收件箱待办与积压、网关、数据政策、最近实跑、最近日志
v2o retry ['<URL>']         # 清掉收件箱里的失败标记，让它重新参与自动处理
v2o outcome [init]          # 结果信号：写入的笔记你有没有改 / 删 / 挪 / 复习过
v2o rate <笔记名> good|bad  # 想标的时候才标
v2o log [-f]                # 看日志
v2o stats [--days N]        # 运行统计：原因码、成功路径、各阶段耗时、质量漂移
v2o canary [report|rebase [--run]]  # 3 条固定视频各重跑 hy4 2 次，和冻结基线比，发现模型被悄悄换掉
v2o fetch '<URL>'           # 只抓取，不调模型（调试用）
v2o gateway [start|stop]    # 看 hy4 网关是否在线；start 用 detached-run 拉起（在 Terminal.app 里运行）
v2o schedule on|off         # 每日定时处理收件箱
v2o models [reset [模型…]]  # 看模型链状态（降级、冷却、付费清单）
v2o review pack|save|stats  # 外部盲评：打包材料、存档评审、台账统计（docs/REVIEW.md）
v2o publish                 # 维护者用：跑全部测试后同步到公开仓库
```

选项：`--refresh` 重新下载字幕，`--force` 重复时仍处理（另存为 `(2)`），`--sleep N` 每条之间等 N 秒（防 B 站 567 限流）。

## 配置

`~/.config/v2o/config.sh`：`V2O_VAULT`（vault 路径）、`V2O_ENGINE`（hy4 / claude）、`V2O_LLM_MODEL`、`V2O_LLM_BASE`、`V2O_COOKIES_BROWSER` / `V2O_COOKIES_FILE` 等。网关 key 放 `~/.config/v2o/llm.key`。全部开关见 [references/operations.md](references/operations.md)。

成本与隐私的默认值：Claude 兜底每次最多 2 美元（`V2O_CLAUDE_BUDGET`，`off` 关闭）；同一批连续 3 条都要 Claude 重写就暂停（`V2O_CLAUDE_STREAK`）；设了付费清单 `V2O_PAID_MODELS` 时，清单里的模型要先同意才用，清单读坏时除 `:free` 外一律先问。发给网关的只有字幕和元数据；关注点和同频道笔记名只在记录了 `V2O_LLM_DATA_POLICY` 后才发。

## 流程

```
查重 → 抓字幕（yt-dlp → Agent Reach[B 站] → 本地 ASR，每个来源都过完整性检查，不合格就降级）
     → hy4 起草 → 质检（啰嗦 / 覆盖与深度 / 事实与引用）→ 一轮修订（两层守卫）
     → 确定性整理（双链、Canvas、叙事类标题）→ finalize 校验写入（失败回喂 hy4 修错 ≤2 轮）
     → 仍失败：Claude sonnet 修稿 → Claude opus 重写
```

- **网关预检**：处理视频和跑 canary 前先连一次网关，连不上就直接报错暂停，不白抓字幕；`v2o gateway start` 拉起网关。
- **失败分流**：网关不可用、配置错误、内部错误时整批暂停，不调 Claude；单条视频被网关拒绝时只影响这一条。
- **Claude 兜底的权限**：`--restricted`，文件工具只限工作目录，Bash 只放行 finalize，剔除密钥环境变量。用真实 Claude 测过，越界读写和执行代码的尝试全部被拒，见 [docs/ROADMAP.md](docs/ROADMAP.md)。
- **运行记录**：每条链接的终态写进 `~/.local/share/v2o/runs.jsonl`（超 5000 行按月归档；清缓存不丢，旧位置首次运行自动迁移），`v2o stats` 汇总。

## 测试与评测

```bash
python3 tests/run_all.py          # 全部（约 1 分钟）：临时 HOME/XDG 隔离，不碰本机状态；绑不了端口的用例 skip
v2o doctor                        # 一次查依赖、vault 可写、key 权限、cookie、网关

python3 tests/test_ladder.py    # 假网关 + 假 claude 跑真 bin/v2o（需能绑定本地端口）
python3 tests/test_lint.py      # 质检规则、可执行内容白名单
python3 tests/test_guard.py     # 修订/修错守卫、双链裁剪与对齐、Canvas 整理
python3 tests/test_fetch.py     # 字幕完整性检查、来源降级、Agent Reach 字段校验
python3 tests/test_runs.py      # 运行记录与统计
python3 tests/test_run.py       # Claude 环境变量白名单、预算、超时、成本熔断、空输出
python3 tests/test_failover.py  # 模型链降级、付费闸门、断线记 busy
python3 tests/test_publish.py   # 发布前检查（白名单、脱敏、测试）
python3 tests/test_review.py    # 外部盲评的打包、整页解析、证据核验
python3 tests/test_vcp_share.py # 与 vcp bench 共用模型判断
python3 tests/test_series_hint.py  # 合集提示
python3 tests/test_canary.py    # canary 判定
python3 tests/test_gateway.py   # 网关存活判定、canary 离线时不跑
python3 tests/test_card.py      # 发给网关的任务卡（笔记名、不外发本机路径）
python3 tests/test_exit_codes.py  # 退出码与 references/exit_codes.tsv 一致（ast 扫描）
python3 tests/test_series.py    # 合集导入跳过会员视频、收件箱积压提示
python3 tests/test_outcome.py   # 结果信号：快照与现状比对、rate
python3 tests/test_doctor.py    # v2o doctor：缺依赖、key 权限、vault 不可写、网关不通
```

以上测试都不联网、不花额度。另有：
- `scripts/v2o_bench.py <输出目录> <缓存id>…`：用缓存字幕批量跑 hy4，对比改提示词或阈值前后的效果。
- `scripts/v2o_calib.py`：用 vault 里的 Claude 笔记验证质检门槛（交换对照、时间切分留出、分层、浅化削弱）。
- `tests/canary_claude.py`：真实 Claude 的权限金丝雀测试，**会花少量额度**，手动运行。

## 文档

| 文件 | 内容 |
|---|---|
| [SKILL.md](SKILL.md) | 完整流程（给 Claude 的技能说明，也是开关和退出码的权威说明） |
| [REPO.md](REPO.md) | GitHub 仓库 → 笔记的流程 |
| [references/prompt-llm.md](references/prompt-llm.md) | hy4 的任务说明（写作规则改这份） |
| [references/playbook-agent.md](references/playbook-agent.md) | Claude 兜底的作业手册 |
| [references/tutorial-beginner.md](references/tutorial-beginner.md) | 新手教程 |
| [docs/REVIEW.md](docs/REVIEW.md) | 给外部评审的说明包 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 六轮评审建议的核实、实测证据与处理结果 |

## 许可

MIT，见 [LICENSE](LICENSE)。
