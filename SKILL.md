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
退出码 3 = 无字幕（且没装 mlx_whisper），4 = 下载失败（提示用户在 `~/.config/v2o/config.sh` 设 `V2O_COOKIES_BROWSER=chrome`）。失败就跳过该链接，继续下一个。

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
视频默认 `V2O_ENGINE=hy4`：`scripts/v2o_llm.py` 经 new-api 网关调 hy4 起草 → `v2o_lint.py <note> <W>` 质检三类问题：啰嗦（补充/套话/重复句/callout 超额）、遗漏（正文低于字幕字数的 40%，或某时段没有任何时间戳）、事实锚定（数字/外文词/带「·」人名在字幕里找不到，且该行没标「补充/待核实」）→ 有问题时做一轮修订（守卫：时间戳覆盖 ≥90%、知识点不减、问题数下降、过 finalize，否则保留草稿）→ finalize 修错 ≤2 轮。
仍失败时两级兜底：先让 Claude（`V2O_REPAIR_MODEL`，默认 sonnet）只按 finalize 报错修 hy4 稿；还不行才由 `V2O_MODEL` 从字幕完整重写。`V2O_REPAIR_MODEL=off` 跳过修稿。
单条链接的处理阶梯在 `scripts/v2o_run.py`（bin/v2o 只做参数解析与收件箱）。`v2o_llm.py` 退出码：6 网关不可用（连不上 / 5xx / 429）、7 配置错误（缺 key / 401 / 403 / 404 / 422，或两次 400 且最小探针也失败）、8 只是这一条被拒（两次 400 但探针正常，或超过 `V2O_LLM_CTX` 预估；直接 Claude 重写，失败只记本条）、70 内部错误、1 没有稿子、2 有稿未过校验。每条链接的终态写进 `$V2O_CACHE/runs.jsonl`（原因码、阶段耗时、初稿指标），`v2o stats` 汇总。Claude 兜底以 `--restricted` 运行：文件工具只限工作目录，Bash 只放行 finalize，环境变量里的网关 key、cookie 等密钥被剔除。6 和 7 默认暂停：本条及之后的链接留在收件箱、不记失败次数、不调 Claude（6 可用 `V2O_GATEWAY_DOWN=claude` 改为回退）。2 先 Claude 修稿再重写；1 直接重写（此前已用关推理的 hy4 免费重试过一次）。
任务说明 `V2O_LLM_PROMPT`：slim（默认，`references/prompt-llm.md`，无工具单次调用专用，改写作规则改这份）/ full（SKILL 摘录 + 作业手册）。
推理模式 `V2O_LLM_REASONING`：none（默认；A/B 实测快 3.4 倍、0 失控、内容量持平）/ retry（首次带推理、重试关推理）/ high；关推理用 `reasoning_effort: "none"`。改阶梯后跑 `python3 tests/test_ladder.py`（假网关 + 假 claude，需能绑定本地端口）。
在终端里运行时逐阶段显示进度（hy4 流式 token 数、质检、修订、校验写入）；`~/.local/share/v2o/venv` 装了 rich 就原地刷新，否则纯文本；定时任务只写日志。
改提示词或阈值后用 `scripts/v2o_bench.py <输出目录> <缓存id>…` 拿缓存字幕回归对比（只调 hy4，写临时 vault）。
每版草稿存进 `$W/drafts/`，过程记录在 `$W/llm_log.json`，`result.json` 的 `engine` 字段标明实际引擎。网关 key 放 `~/.config/v2o/llm.key`。`V2O_ENGINE=claude` 只用 Claude；仓库链接始终用 Claude。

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
