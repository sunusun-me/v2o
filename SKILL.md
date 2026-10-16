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
退出码 3 = 无字幕（且没装 mlx-whisper），4 = 下载失败（提示用户在 `~/.config/v2o/config.sh` 设 `V2O_COOKIES_BROWSER=chrome`）。失败就跳过该链接，继续下一个。

## 2. 读材料
读 `$W/ctx.json`（标题、频道、时长、章节、`ts_link` 时间戳链接模板、`focus`）和 `$W/transcript.md`（每行 `[mm:ss] 文本`，按章节/15 分钟分块）。
transcript 很长时按 `## [..]` 分块用 offset/limit 分段读，**不要只读开头就动笔**。

## 3. 两遍提炼（深度来源）
**第一遍 · 结构图**（通读全部之后）：视频要解决的问题、核心论点（≤3 条）、3–7 个一级模块、关键概念清单。若 `focus` 非空，结构上向它倾斜，但不丢主线。

**第二遍 · 逐块深挖**（每个模块回到对应原文重读）：每个知识点必须有
定义/主张 → 依据或例子 → 适用条件与局限 → 可点击时间戳。
- 区分「视频说的」和「我的补充/推断」，后者只能进 `[!question]` / `[!tip]` 并注明「（补充）」。
- 数字、人名、引文以 transcript 为准；自动字幕可能听错的专有名词标「待核实」。

**关联已有笔记**：对 5–10 个关键概念运行 `rg -l -i --glob '*.md' "<概念>" "$V2O_VAULT" | head -5`。命中就用那篇笔记的确切文件名做 `[[双链]]`；未命中的核心概念也写成 `[[概念]]`。新链接每篇 ≤15 个。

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
