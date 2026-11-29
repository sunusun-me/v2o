---
name: video-to-obsidian
description: 把视频链接（YouTube/Bilibili 等）或 GitHub 仓库链接提炼成带 frontmatter、callout、双链的中文 Obsidian 知识笔记和配套 Canvas。视频出一篇笔记；仓库出总览 + 模块笔记互链 + 架构 Canvas。用户说「v2o <链接>」、「视频转笔记」、「解读这个 GitHub 项目」、「把这个仓库做成 Obsidian 笔记」，或处理收件箱时使用。
---

# 视频 → Obsidian 知识笔记 + Canvas

分工原则：**脚本做确定性的事，模型只做理解和提炼。**
- 抓字幕/元数据、去重、分块、缓存 → `scripts/v2o_fetch.py`
- 校验、Canvas 坐标布局、防覆盖写入 vault → `scripts/v2o_finalize.py`
- 你（模型）→ 读 transcript.md，写 `note.md` 和 `canvas_spec.json`

下文 `$SKILL` 指本 skill 目录（`~/.agents/skills/video-to-obsidian`，canonical 真源；`~/.claude/skills/` 与 `~/.cursor/skills/` 下是指向它的软链）。

## 入口

> **链接是 `github.com/...` 时，不走下面的视频流程**：先运行
> `W=$(python3 $SKILL/scripts/r2o_fetch.py "<URL>" --focus "<关注点>")`，
> 然后读 `$SKILL/REPO.md` 并严格按它执行，最后用 `scripts/r2o_finalize.py "$W"` 校验写入。

- 用户在对话里说「v2o <链接…>」：对每个链接依次走 1→5 步，最后统一汇报。
- 由 `v2o` 命令无头调用时：提示词已给出工作目录，直接从第 2 步开始。
- 用户想稍后处理：`v2o add <链接> [关注点]` 放进收件箱；`v2o inbox` 批量处理。

## 1. 抓取（确定性）
```bash
W=$(python3 $SKILL/scripts/v2o_fetch.py "<URL>" --focus "<用户关心的角度，可空>")
```
最后一行输出是工作目录 `~/.cache/v2o/<站点-id>/`。命中缓存就不会重下。
字幕来源按顺序降级：yt-dlp 字幕 → Agent Reach（仅 B 站）→ 本地 ASR（mlx_whisper）。每个来源的产出都要过完整性检查（覆盖不到时长的 80%、起点过稀、倒序超过 5% 都算不合格），不合格就换下一个来源；不合格的字幕不会写进缓存。
yt-dlp 遇到 412/429/567 限流时自动指数退避重试（默认最多 3 次，从 20 秒起，带抖动；`V2O_FETCH_RETRIES`、`V2O_FETCH_BACKOFF` 可调）。本地 ASR 按 10 分钟分块转写（`V2O_ASR_CHUNK`），每块的结果存进 `$W/asr_chunks/`，中途失败或被中断后重跑，只转写还没完成的块；已下载的 `audio.m4a` 会直接复用。
退出码 3 = 所有来源都没有合格字幕（stderr 逐个列出原因）；4 = 下载失败（提示用户在 `~/.config/v2o/config.sh` 设 `V2O_COOKIES_BROWSER=chrome`）；5 = cookie 问题（B 站 SESSDATA 已过期，或 cookie 无效、站点要求登录），记为 `fetch_cookie`，提示用户重新导出 `V2O_COOKIES_FILE` 或运行 `agent-reach login bilibili`。cookie 过期本身不会拦下抓取，因为公开视频不登录也能抓；只有最终失败时才归到 cookie。yt-dlp 失败时按 stderr 归类（先只看 ERROR 行，没有 ERROR 行才看全部），写进 `runs.jsonl` 的 `fail_class` / `fail_line`（截断到 200 字，去掉 cookie 值和家目录）：`rate_limit`、`bot_check`（YouTube「确认不是机器人」，不算 cookie）、`age_or_member`（会员专属 / 年龄限制）、`private`（私享，补 cookie 可能能抓）、`unavailable`、`extractor_broken`、`network`、`cookie`、`other`；`bot_check` / `extractor_broken` 时若 yt-dlp 版本落后 30 天以上提示升级。`age_or_member`、`unavailable` 大概率是永久失败：原因加「永久失败：」前缀，收件箱里同一条**连续两次**都是这个前缀才记满、不再自动重试；`v2o retry [链接]` 清掉失败标记。合集 / 名录导入（`v2o -s`）时，yt-dlp 扁平列表 `availability` 为 subscriber_only / premium_only / needs_auth / private 的条目直接跳过（字段缺失不等于公开，抓取时归类仍兜底；B 站扁平列表没有对应字段）。`v2o stats` 列出各类别和例句。全部退出码登记在 `references/exit_codes.tsv`。失败就跳过该链接，继续下一个。

## 1.1 下载失败回退（通用）
若 `v2o_fetch.py` 退出码 3/4，或 `yt-dlp` 报 `Unable to extract initial state`：
1. 先跑 `export PATH="/opt/homebrew/bin:$PATH" && yt-dlp --version`；若仍报错，在 `~/.config/v2o/config.sh` 设 `V2O_COOKIES_BROWSER=chrome` 或 `safari` 后重试。
2. 若仍失败，**不要把未成功的下载命令当完成**；直接告诉用户：需要他把音频/视频文件手动放到 `~/.cache/v2o/<站点-id>/`，文件名任意，常见做法是 `audio.m4a` 或 `video.mp4`。
3. 用户放好文件后，跑 `python3 $SKILL/scripts/v2o_fetch.py "<URL>" --refresh` 让脚本接续 ASR/清洗；不要自己拼接 ffmpeg 命令，除非用户明确要求。

> **Bilibili 特有**：2026-10 起新页面不再提供 `window.__INITIAL_STATE__`，`yt-dlp` 即使最新版也可能解析失败。curl/ffmpeg 直接下 CDN 会收到 403，浏览器里的 `fetch`/`XHR` 也无法跨域导出流；此时必须用户手动提供本地媒体文件。

> **B 站备用来源（Agent Reach）**：`v2o_fetch.py` 在 yt-dlp 取不到 B 站元数据或字幕时，自动改用 Agent Reach 自带的 bili-cli（`~/.agent-reach/tools/bili-cli`，沿用它的登录态），顺序是 yt-dlp 字幕 → Agent Reach 字幕 → 本地 ASR。字幕需要登录：让用户自己运行 `agent-reach login bilibili` 扫码，不要代为登录。YouTube 不走这条路（Agent Reach 底层同样是 yt-dlp，限流一起限）。

## 1.2 去重
`v2o` 的直接处理、`add`、`inbox` 和 GitHub 仓库链接都会在抓取前查重，查重范围是 `V2O_DEDUPE_DIR`（未设置时用 `V2O_VAULT`）。视频按链接和原标题比对，仓库只按链接比对；`v2o_finalize.py` 写入前再按笔记标题查一次。命中时提示重复并跳过，不写入；finalize 以退出码 5 结束，这不是校验错误，不要改标题重试。
在对话里处理时，抓取前先运行 `python3 $SKILL/scripts/v2o_dedupe.py "<URL>" "${V2O_DEDUPE_DIR:-$V2O_VAULT}"`：有输出就告诉用户已有哪篇笔记，并跳过该链接。用户明确要重做时用 `v2o --force`，或给 finalize 设 `V2O_FORCE=1`，结果另存为 ` (2)`。

## 1.3 合集追加
`v2o -s '<合集链接>'`（同 `v2o series`）列出清单，把新视频放进收件箱，不下载也不调模型；之后用 `v2o inbox` 处理。第一次取清单前 10 条并记录全部视频（`--limit N` 改数量，`--all` 全部导入），之后只追加清单里新出现的视频。不写链接时检查博主名录 `V2O_CREATORS`（默认是收件箱同目录的 `creators.md`，一行一个链接，删除即停止跟进，行首加 `#` 暂停）；写链接时成功后自动加入名录，`--limit 0` 只建基线。状态在 `~/.config/v2o/series.json`。合集视频只按链接查重，不按标题，避免把同名的不同集误判为重复。
支持 B 站合集和系列链接、YouTube 频道 `/videos` 与播放列表。B 站 UP 主主页未登录时常被风控返回 412，需要在 `config.sh` 设置 `V2O_COOKIES_FILE`，指向含 `SESSDATA` 的 Netscape 格式文件；主页只读最新 30 条，遇 412 自动重试。cookie 失效后重新导出并覆盖该文件。

## 2. 读材料
读 `$W/ctx.json`（标题、频道、时长、章节、`ts_link` 时间戳链接模板、`focus`）和 `$W/transcript.md`（每行 `[mm:ss] 文本`，按章节/15 分钟分块）。
transcript 很长时按 `## [..]` 分块用 offset/limit 分段读，**不要只读开头就动笔**。

## 2.5 引擎（无头 `v2o` 命令）
处理阶梯在 `scripts/v2o_run.py`（`bin/v2o` 只做参数解析、收件箱和锁）：查重 → 抓取 → hy4 起草 → 按退出码分流到 Claude 兜底。视频默认 `V2O_ENGINE=hy4`；`V2O_ENGINE=claude` 只用 Claude；仓库链接始终用 Claude。

**hy4 这一级**（`scripts/v2o_llm.py`，经 new-api 网关，key 放 `~/.config/v2o/llm.key`）：
1. 起草：任务卡 = `references/prompt-llm.md` + 输出协议 + 同频道笔记名 + ctx + 整份字幕；流式，`reasoning_effort: "none"`；没按协议输出就重试一次。
2. 质检（`v2o_lint.py`，确定性）：
   - 啰嗦：「补充」超过 15 处、套话、近似重复句、每节 callout 超额。
   - 覆盖与深度：每 10 分钟至少 1 个知识点；连续无引用不超过 8 分钟；知识点数 ≥ min(25, 14 + 0.05×分钟, 分钟)；知识点块字数中位数 ≥ 80。
   - 事实与引用：数字按数值比较、外文按词比较、近形音译人名；时间戳必须是字幕行首（±5 秒）；知识点里的数字和外文词至少一半落在所引时间前 2 分钟到后 6 分钟内。
3. 修订：有问题时做一轮修订。守卫分两层：先硬保留（时间戳 ≥95%、双链 ≥90%、知识点标题 ≥90%、字幕里的数字 ≥95%、正文不少于 min(1500, 草稿的 60%)），再要求确有改善；不满足就保留草稿。
4. 确定性整理（每次 finalize 前）：双链超过 30 个裁到 25；Canvas 每模块最多 6 个知识点、删掉悬空关系；叙事类笔记（正文有「不是已核实事实」声明）的标题补成以「叙事拆解」结尾。
5. finalize 硬校验，失败把报错回喂 hy4 修错，最多 2 轮。

**`v2o_llm.py` 退出码与去向**：

| 退出码 | 含义 | 去向 |
|---|---|---|
| 0 | 已写入 | 完成 |
| 6 | 网关不可用（连不上 / 5xx / 429 退避后仍失败） | 整批暂停，不调 Claude（`V2O_GATEWAY_DOWN=claude` 改为回退） |
| 7 | 配置错误（缺 key、401/403/404/422、两次 400 且最小探针也失败、数值配置写错） | 整批暂停，不调 Claude |
| 70 | 内部错误 | 整批暂停，不调 Claude |
| 8 | 只是这一条被拒（两次 400 但探针正常，或超过 `V2O_LLM_CTX` 预估） | Claude 重写；失败记原因码 `gateway_reject`，只记本条，继续下一条。同一条「被拒后重写仍失败」达到 `V2O_REJECT_REWRITES`（默认 1）次后不再调 Claude，提示人工处理 |
| 2 | 有稿但没过 finalize | Claude 修稿（`V2O_REPAIR_MODEL`，默认 sonnet，`off` 跳过）→ 再不行 Claude 重写（`V2O_MODEL`，默认 opus） |
| 1 | 没有稿子 | Claude 重写 |

暂停时本条及之后的链接留在收件箱，不记失败次数。

**Claude 兜底的权限**：以 `--restricted --permission-prompts none` 运行，不给 `--add-dir`。文件工具只能用在工作目录 `$W` 里；Bash 只放行 finalize 一条命令；skill 文档以只读副本放在 `$W/_skill/`，vault 笔记名清单放在 `$W/vault_index.txt`；环境变量里名字含 KEY/TOKEN/SECRET/COOKIE 等的被剔除，只保留 Claude 自己登录要用的 `ANTHROPIC_*`、`CLAUDE_CODE_OAUTH*`；云凭证（`AWS_*`、`GOOGLE_APPLICATION_CREDENTIALS`）只在设置了 `CLAUDE_CODE_USE_BEDROCK` / `CLAUDE_CODE_USE_VERTEX` 时保留；`V2O_CLAUDE_BUDGET` 可设单次预算上限。真实 Claude 金丝雀测试见 `tests/canary_claude.py`（会花少量额度）。

**网关预检**：视频链接在查重之后、抓取之前先查一次网关（`scripts/v2o_gateway.py`，GET `/api/status`，5 秒超时）：返回 new-api 的形态（`success` 为真、`data.system_name` 存在）才算在线；连不上，或端口上是别的服务，都记 `gateway_down` 暂停整批，不抓字幕，提示「在 Terminal.app 里运行 `v2o gateway start`」。鉴权、模型名、5xx、限流仍按上表分流。`v2o gateway stop` 只停由 start 拉起的 detached-run 任务（发 Ctrl-C 正常退出），别处起的不碰。**外发数据**：任务卡不含 ctx 的本机路径 `work`；`V2O_LLM_DATA_POLICY` 没记录时也不发 `focus`（hy4 上游是 new-api 渠道 hermes.nous.portal → inference-api.nousresearch.com，数据政策未核对）。`v2o canary` 开跑前同样预检，离线时退出 6，不跑评测、不写历史。`v2o status` 显示网关状态。`V2O_GATEWAY_DOWN=claude` 时跳过预检。
`v2o gateway start` 用 `~/.agents/bin/detached-run` 在独立 tmux 会话里以 `PORT=<V2O_LLM_BASE 的端口> ./new-api` 拉起网关（目录 `V2O_GATEWAY_DIR`，默认 `~/Documents/Project/new-api`；任务名 `V2O_GATEWAY_JOB`，默认 new-api），最多等 30 秒确认上线。要比 Claude 会话活得久，请在 Terminal.app 里运行；运行期间 detached-run 用 `caffeinate -is` 阻止系统休眠。不用 launchd：launchd 作业没有「文稿」目录权限。

**结果信号**：视频笔记写入成功后自动记快照（`$V2O_CACHE/outcome/`、`outcome.jsonl`）。`v2o outcome` 比对 vault 现状：没动 / 小改 / 大改（行级改动 >30%）/ 挪了 / 改名（按 frontmatter `source` 找回）/ 删了 / status 变了；`v2o rate <笔记名> good|bad [备注]` 想标才标；`v2o outcome init` 给已有笔记补基线。

**记录与观测**：每版草稿存进 `$W/drafts/`，过程记在 `$W/llm_log.json`，`result.json` 的 `engine` 字段标明实际引擎。每条链接的终态追加一行到 `$V2O_CACHE/runs.jsonl`（原因码、成功路径、各阶段耗时、初稿指标、修订守卫数值；`V2O_RUNS=0` 关闭），`v2o stats [--days N]` 汇总；质量漂移按时长分桶（<30 / 30–90 / ≥90 分钟）比较每分钟知识点、每个知识点的字数、每小时事实问题，每桶满 20 条实跑才比较。`v2o canary` 用 3 条固定缓存视频（`V2O_CANARY_IDS`）各重跑 hy4 2 次（`V2O_CANARY_RUNS`），和**冻结基线**比较：基线是最近一次 rebase 之后每条视频最早的 10 次成功，每条满 8 次才判定；主指标是知识点：本批 log(值 / 基线中位数) 的均值低于 −t(df)·SE 才告警（单侧 5%，df = 基线次数 − 视频数），字数只展示；σ 超过 0.25 时提示功效不足、建议加跑。退出码非 0、模型名变了也告警。有意改了模型 / 提示词 / 质检规则后运行 `v2o canary rebase --run [原因]`：重设并立刻跑满 8 轮建新基线；建基线期间若本批降到旧基线的 60% 以下仍告警；新基线建好后报告新旧基线之比，低于 75% 提醒确认（防止 rebase 接受了退化的模型）。历史在 `$V2O_CACHE/canary.jsonl`，网关不可用时不跑。`v2o status` 还显示数据政策、网关、最近一次实跑 / 成功、收件箱积压（条目没有日期，用收件箱文件的修改时间近似）。终端里逐阶段显示进度，`~/.local/share/v2o/venv` 装了 rich 就原地刷新；定时任务只写日志。

**常用开关**：`V2O_LLM_PROMPT` slim（默认）/ full；`V2O_LLM_REASONING` none（默认，A/B 实测快 3.4 倍、0 失控）/ retry / high；`V2O_LLM_MAX_TOKENS`（32000）、`V2O_LLM_READ_TIMEOUT`（120 秒）、`V2O_LLM_TOTAL_TIMEOUT`（900 秒）、`V2O_LLM_CTX`（模型上下文 token 数，默认 520000：实测 hy4 接受 52.4 万 token 输入；设 0 关闭预估）。

**改动后怎么验证**：
- `python3 tests/test_ladder.py`（假网关 + 假 claude 跑真 `bin/v2o`，需能绑定本地端口）、`test_lint.py`、`test_guard.py`、`test_fetch.py`、`test_runs.py`、`test_run.py`、`test_canary.py`、`test_gateway.py`、`test_card.py`、`test_exit_codes.py`、`test_series.py`、`test_outcome.py`，都不联网、不花额度。
- 改提示词或阈值：`scripts/v2o_bench.py <输出目录> <缓存id>…` 用缓存字幕回归对比（只调 hy4，写临时 vault）。
- 改质检规则：`V2O_VAULT=… python3 scripts/v2o_calib.py [hy4 笔记目录…]` 用 vault 里的 Claude 笔记做交换对照、时间切分留出、分层通过率和浅化削弱。

## 3. 两遍提炼（深度来源）
> 执行 agent（如 Hermes / hy4-flash）第一次做提炼前，先读 `references/playbook-agent.md`（逐条自检清单 + finalize 全部硬校验 + 修错表）。给人看的入门教材是 `references/tutorial-beginner.md`。

**第一遍 · 结构图**（通读全部之后）：视频要解决的问题、核心论点（≤3 条）、3–7 个一级模块、关键概念清单。若 `focus` 非空，结构上向它倾斜，但不丢主线。

**第二遍 · 逐块深挖**（每个模块回到对应原文重读）：每个知识点必须有
定义/主张 → 依据或例子 → 适用条件与局限 → 可点击时间戳。
- 区分「视频说的」和「我的补充/推断」，后者只能进 `[!question]` / `[!tip]` 并注明「（补充）」。
- 数字、人名、引文以 transcript 为准；自动字幕可能听错的专有名词标「待核实」。

**关联已有笔记**：对 5–10 个关键概念运行 `rg -l -i --glob '*.md' "<概念>" "$V2O_VAULT" | head -5`。命中就用那篇笔记的确切文件名做 `[[双链]]`；未命中的核心概念也写成 `[[概念]]`。新链接每篇 ≤15 个。v2o 兜底调用时没有 vault 读权限、也不能跑 `rg`：改用 Grep 工具在工作目录的 `vault_index.txt`（vault 笔记文件名清单）里查。

## 4. 写 `$W/note.md`
时间戳只写 `[12:34]` 或 `[1:02:03]`（照抄 transcript 里的时间），**不要自己拼链接，也不要写脚本换算**——finalize 会自动转成可点击链接并校验不超出时长。

```markdown
---
title: "<中文标题>"
aliases: ["<原标题>"]
source: "<ctx.url>"
channel: "<ctx.channel>"
published: <ctx.published>
duration: "<ctx.duration>"
created: <ctx.today>
type: video-note
tags: [视频笔记, <3-6 个主题标签，无空格>]
status: 待复习
canvas: ""
---

# <中文标题>

> [!abstract] 一句话总结
> ……

> [!info] 视频信息
> <频道> · <时长> · [原视频](<url>)

## 核心论点
1. …… [mm:ss]

## 知识结构
### 1. <模块名>
- **[[概念]]**：定义/主张 [mm:ss]
  - 依据/例子：……
  - 适用条件与局限：……

> [!example] 案例
> ……

> [!warning] 常见误区
> ……

## 方法 / 步骤（视频有可操作流程时）
1. ……

## 概念速查
| 概念 | 一句话解释 | 时间戳 |
|---|---|---|

> [!question] 待验证 / 我的疑问
> - ……

> [!tip] 可迁移到我的项目
> - ……（确有关联才写）

## 相关笔记
- [[……]]
```
`canvas:` 留空即可，finalize 会填。

## 5. 写 `$W/canvas_spec.json`（只写结构，不写坐标）
```json
{"sections": [
   {"key": "s1", "title": "模块名", "points": [
      {"key": "p1", "text": "知识点（≤40 字）"},
      {"key": "p2", "text": "……"}]}],
 "relations": [{"from": "p1", "to": "p4", "label": "导致"}]}
```
3–7 个模块，每模块 2–6 个知识点，跨模块关系 ≥2 条，label 用动词：导致/支撑/对立/前提/举例/演进为。

## 6. 校验并写入（确定性）
```bash
python3 $SKILL/scripts/v2o_finalize.py "$W"
```
退出码非 0 时 stderr 会逐条列出问题（缺字段、时间戳不一致、callout/双链/时间戳数量不足、模块数不合规…）。逐条修正后重跑，直到通过。**不要自己往 vault 写文件**，也不要为了过校验删减真实内容去凑格式。
成功后 stdout 是 JSON：笔记与 Canvas 路径、知识点数、待核实数。

## 7. 汇报
每个视频一行：笔记名、知识点数、待核实条数；失败的写原因。不复述笔记内容。
