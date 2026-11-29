# v2o 评审包（第二轮）

> 请先读本文，再按需看源码（`bin/`、`scripts/`、`references/prompt-llm.md`、`tests/`）。
> 第一轮评审的 10 条建议已逐条核实并落地，过程与证据见 [docs/ROADMAP.md](ROADMAP.md)。
> 这一轮想要的是**第一轮没覆盖到的**、具体可执行的建议：改哪个文件哪段逻辑、为什么、怎么验证。请不要重复第 4 节里已经做完的事。

## 1. 这是什么

`v2o` 是本地命令行工具：给它一个 YouTube / B 站链接，抓字幕，让大模型提炼成中文 Obsidian 知识笔记（frontmatter、callout、`[[双链]]`、可点击时间戳）和配套 Canvas，校验后写入 vault。

分工原则：**脚本做确定性的事，模型只写两个文件**（`note.md`、`canvas_spec.json`）。起草用免费网关模型 `tencent/hy4-flash:free`（下称 hy4），Claude 只做兜底。

## 2. 现在的流程

```
入口   v2o <URL> | v2o add → 收件箱 → v2o inbox | v2o -s 合集 | launchd 定时（默认关）
抓取   v2o_dedupe.py 查重 → v2o_fetch.py：yt-dlp 字幕
         → B 站失败时用 Agent Reach 自带的 bili-cli 取元数据与带时间轴字幕（借用 v2o cookies.txt 的登录）
         → 本地 ASR（mlx_whisper）
起草   v2o_llm.py：任务卡 = references/prompt-llm.md（~2.2k 字）+ 输出协议 + 同频道笔记名 + ctx + 整份字幕
         hy4 流式调用，reasoning_effort="none"（关推理），没按协议输出就重试一次
质检   v2o_lint.py（确定性，不调模型）
         啰嗦：「补充」>15、套话、近似重复句、每节 callout 超额（按超出量计严重度）
         覆盖：视频切 8 段，每段不同时间戳 ≥2、知识点 ≥2；连续无引用 ≤ max(10 分钟, 时长/10)；字数只记录
         事实：数字按数值比较（中文数字、万/億、k/M/B）、外文按词（去变音符、拆驼峰）、近形音译人名
修订   有问题且草稿能过校验 → 一次 hy4 修订
         守卫两层：硬保留（时间戳 ≥95%、双链 ≥90%、知识点标题相似 ≥90%、字幕数字 ≥95%）
                   + 改善（啰嗦/覆盖不变差，且确有改善；事实问题容差 +3）
整理   每次 finalize 前（确定性）：双链 >30 裁到 25；Canvas 每模块 ≤6 点、删悬空关系
写入   v2o_finalize.py 硬校验后写 vault；失败 → stderr 回喂 hy4 修错 ≤2 轮
兜底   退出码分流：6 网关不可用 / 7 配置错误 → 整批暂停，不调 Claude
                   2 有稿未过 → Claude sonnet 修稿 → opus 重写；1 无稿 → opus 重写
显示   终端逐阶段进度（rich 可选）
```

## 3. 实测数据（全部本机实跑，只调 hy4）

| 阶段 | 对比 | 关键结果 |
|---|---|---|
| 关推理（30 次） | high vs none | 平均 210 秒 → 62 秒；推理失控 4 → 0；知识点 26.7 vs 24.9，字数 6424 vs 7097 |
| 精简提示词（30 次） | full vs slim | 质量打平；固定说明 7.6k → 2.2k 字 |
| 质检与整理（20 次） | 改前 vs 改后 | 修订采纳 3/8 → 7/8；修错轮 1 → 0；覆盖达标 6/10 → 10/10；双链 >30 的笔记 4 → 0；知识点 27.3 → 30.7 |
| 事实锚定 | 31 篇真实笔记回放 | 告警 20 → 13，首次抓到「巴丰特→巴菲特」 |

测试：`tests/test_ladder.py`（假网关 + 假 claude 跑真 bin/v2o，8 个场景）、`tests/test_lint.py`（18）、`tests/test_guard.py`（13）。
评测：`scripts/v2o_bench.py <输出目录> <缓存id>…`，5 条固定视频（22 分–3.5 小时，中英文）。

## 4. 第一轮建议的处理（不必再提）

| # | 建议 | 结果 |
|---|---|---|
| 1 | hy4 关推理 | ✅ 默认 none（本网关 `"no_think"` 会 400，`"none"` 有效） |
| 2 | 兜底阶梯按失败类型分流 | ✅ 退出码 6/7/1/2，缺 key 与 401 不再走 Opus |
| 3 | 流式提前掐断 | ⏸ 关推理后 30 次 0 失控，暂不做 |
| 4 | 重写修订守卫 | ✅ 两层守卫 |
| 5 | 换掉「每分钟 80 字」 | ✅ 逐时段覆盖，字数只记录 |
| 6 | 无工具专用提示词 | ✅ `references/prompt-llm.md` |
| 7 | ground 三个缺陷 | ✅ 数值比较、中文数字、补充行近形检查 |
| 8 | 引用保真 / 近形人名 | 近形 ✅；引用保真 ⏸（英文字幕→中文笔记时字符重合率天然为 0） |
| 9 | 长视频先出提纲 | ⏸ 3.5 小时视频单次已 8/8 覆盖，暂不做 |
| 10 | 主控迁 Python | 未做，待定 |

## 5. 这一轮想听意见的问题

1. **深度怎么衡量**：hy4 笔记约 7k 字、30 个知识点，Opus 基线约 13k 字。现有指标都是「有没有」（覆盖、格式、事实锚定），没有「深不深」。有没有不调模型、或只调一次便宜模型就能稳定打分的深度指标？
2. **跨语言引用保真**：英文字幕 → 中文笔记，怎么不靠大模型判断「这个知识点确实是 [mm:ss] 附近说的」？
3. **近形人名检查**靠「音译常用字集合 + 字幕变体出现 ≥2 次 + 不从已知词中间截」三条启发式（`v2o_lint.py` 的 `TRANSLIT` 与 `ground()`）。误报/漏报的结构性改法？
4. **覆盖阈值**（8 段、每段 ≥2 时间戳 ≥2 知识点）对 20 分钟和 3.5 小时视频用同一套是否合理？
5. **单点依赖**：起草只依赖一个免费网关模型。在 hy4 和 Claude 之间要不要再插一级别的免费模型？怎么选、怎么验证不降质？
6. **Agent Reach 耦合**：`v2o_fetch.py` 直接调用它装的 bili-cli 路径和凭证格式（`~/.agent-reach/tools/bili-cli`、`credential.json` 字段）。上游升级时怎么防止静默失效？
7. **还缺哪些测试**：现有测试覆盖兜底阶梯、事实锚定、守卫、整理。哪些失败模式还没有测试保护？
8. **第一轮 #10（主控迁 Python）** 现在值不值得做？

## 6. 目录

```
README.md                 简介与用法
docs/REVIEW.md            本文
docs/ROADMAP.md           第一轮建议的核实、排期与每阶段证据
SKILL.md                  给 Claude 的技能说明（含 2.5 节引擎说明）
bin/v2o                   主控（bash）
scripts/
  v2o_llm.py              hy4 执行器：起草 / 质检 / 修订 / 整理 / 修错 / 流式 / 退出码
  v2o_lint.py             质检：啰嗦 / 覆盖 / 事实锚定；trim_links
  v2o_fetch.py            抓取；B 站失败走 Agent Reach
  v2o_finalize.py         硬校验 + Canvas 布局 + 写入 vault
  v2o_bench.py            回归评测；v2o_ui.py 终端进度
  v2o_dedupe.py / v2o_inbox.py / v2o_series.py
references/prompt-llm.md  hy4 用的任务说明（写作规则改这份）
tests/                    test_ladder.py / test_lint.py / test_guard.py / fixture/（合成素材）
```
