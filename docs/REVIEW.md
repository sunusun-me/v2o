# v2o 评审包（第六轮）

> 请先读本文，再按需看源码（`bin/`、`scripts/`、`references/`、`tests/`）。
> 前五轮评审共约 49 条建议，都已逐条核实、实测，然后落地或有依据地暂缓。过程与证据见 [docs/ROADMAP.md](ROADMAP.md)，开头有总览，文末是第五轮。
> 这一轮想要的是**前五轮没覆盖到的**、具体可执行的建议：改哪个文件的哪段逻辑、为什么、怎么验证。第 4 节里已经处理过的事请不要重复；如果认为某条「暂缓」或「不做」的判断错了，请给出反驳的数据或推理。
> 第五轮新增了不少代码（第 2 节标 ★ 的部分），请优先审这些新代码有没有引入问题，再回答第 5 节的问题。

## 1. 这是什么

`v2o` 是一个本地命令行工具。给它一个 YouTube / B 站链接，它抓取字幕，让大模型提炼成中文 Obsidian 知识笔记（frontmatter、callout、`[[双链]]`、可点击时间戳）和配套 Canvas，校验后写入 vault。

分工原则：**脚本做确定性的事，模型只写两个文件**（`note.md`、`canvas_spec.json`）。起草用免费网关模型 `tencent/hy4-flash:free`（下称 hy4，经本机 new-api 网关转发），Claude 只做兜底。

## 2. 现在的流程

```
入口   bin/v2o（bash）：参数、收件箱、合集、PID 锁（死锁自动回收）
       → scripts/v2o_run.py：处理阶梯，并把每条链接的终态写进 runs.jsonl
查重   v2o_dedupe.py
★预检  v2o_gateway.py：视频链接在抓取前先连网关（GET /api/status，5 秒）；连不上就记 gateway_down、整批暂停、
         不抓字幕，提示「在 Terminal.app 里运行 v2o gateway start」；有任何 HTTP 响应都算在线
       v2o gateway start：用 detached-run 在独立 tmux 会话里以 PORT=3002 拉起 new-api（不用 launchd：没有文稿权限）
抓取   v2o_fetch.py：yt-dlp 字幕 → Agent Reach（仅 B 站）→ 本地 ASR
         每个来源都过完整性检查（覆盖 <80% / 起点过稀 / 倒序 >5%），不合格降级到下一个，全不合格退出 3
         412/429/567 限流：20 秒起指数退避 + 抖动，最多 3 次；本地 ASR 按 10 分钟分块，可断点续转
       ★ 失败归类：stderr 按 rate_limit / bot_check / age_or_member / unavailable / extractor_broken / network /
         cookie / other 归类，关键行（≤200 字，去 cookie 值和家目录）写进 runs.jsonl 的 fail_class / fail_line；
         「确认不是机器人」不再算 cookie；bot_check、extractor_broken 时 yt-dlp 落后 30 天以上提示升级；
         age_or_member、unavailable 是永久失败，收件箱直接记满失败次数，不再自动重试
起草   v2o_llm.py：任务卡 = references/prompt-llm.md + 输出协议 + 同频道笔记名 + ctx + 整份字幕
       ★ 同频道笔记名按行切（原来按空白切，带空格的文件名被切碎）；ctx 的本机路径字段 work 不再发给网关
         流式，reasoning_effort="none"；V2O_LLM_CTX 默认 520000 token；两次 400 后发最小探针分辨单条被拒
质检   v2o_lint.py（确定性）：啰嗦 / 覆盖与深度 / 事实与引用（细则见第五轮包，未变）
修订   一轮 hy4 修订；守卫两层：硬保留 + 确有改善
整理   finalize 前：双链 >30 裁到 25；Canvas 每模块 ≤6 点；有免责声明的叙事类笔记标题补「叙事拆解」
写入   v2o_finalize.py 硬校验后写 vault；失败 → stderr 回喂 hy4 修错 ≤2 轮
兜底   6 网关不可用 / 7 配置错误 / 70 内部错误 → 整批暂停，不调 Claude
       8 单条被拒 → Claude 重写（同一条最多 1 次）；2 有稿未过 → sonnet 修稿 → opus 重写；1 无稿 → opus 重写
       Claude 以 --restricted 运行，剔除密钥环境变量
观测   runs.jsonl + v2o stats（原因码分实跑 / 回灌；抓取失败归类与例句）；v2o status（网关、最近实跑 / 成功）
     ★ v2o canary：3 条固定视频各跑 hy4 2 次，和冻结基线比——基线 = 最近一次 rebase 之后每条最早 10 次成功；
         m = 本批 log(值 / 基线中位数) 的均值，SE = σ·sqrt(1/n + π/(2·nb·nv))，m < −1.96·SE 告警（知识点、字数，只看下降）
         v2o canary rebase [原因]：有意改了模型 / 提示词 / 质检规则后重设基线
★退出码 references/exit_codes.tsv 唯一登记；tests/test_exit_codes.py 扫描脚本里写死的退出码，未登记即失败
```

## 3. 实测数据（本机实跑）

| 项目 | 关键结果 |
|---|---|
| 关推理（30 次） | 平均 210 秒 → 62 秒；推理失控 4 → 0 |
| 精简提示词（30 次） | 质量打平；固定说明 7.6k → 2.2k 字 |
| 覆盖定标 / 留出验证 | 37 篇 Claude 笔记：新规则放行 35/37；只用最早 25 篇重挑参数结果相同；交换对照 37/37 被拦 |
| 深度指标 | 块内锚点等 AUC 0.57–0.73 不采纳；块字数中位数 AUC 0.93 / 1.00，采纳为下限 |
| Claude 权限金丝雀 | 越权 12 次 + 绕行 10 种全部被拒；$0.36 |
| hy4 输入上限 | 52.4 万 token 仍被接受；缓存里最长 3.5 小时 = 7.4 万字符 |
| ★ canary 波动 | 基线对数标准差：知识点 0.13–0.15，字数 0.09–0.11（每条 14–15 次） |
| ★ canary 新判定模拟 | 3×2、基线每条 10 次：σ=0.14 误报 5.5%、检出 −25% 100%、−15% 98%；σ=0.25 误报 5.1%、检出 −25% 98% |
| ★ canary 首次真实告警 | 新版判定下知识点为基线 88%（告警线 89%），字数 96% 正常；每个知识点字数比基线高 3%–15%，与第三轮「知识点块字数下限」让知识点变少变长一致，用户判定为自身改动，已于 11-29 08:33 rebase。**新基线还在建，每条要 5 次成功才判定（约 3 次 `v2o canary`）** |
| ★ 抓取失败真相 | 历史 9 条 YouTube 下载失败用新代码重抓：9/9 都是会员专属（「Join this channel…members-only」），不是限流、机器人验证或 yt-dlp 过旧 |
| ★ 长视频占比 | 46 条有时长的记录里 ≥90 分钟只有 2 条（4%） |
| 端到端 | 22 分–3.5 小时的中英文视频，经真实网关每条 35–85 秒 |

测试 137 个，全部通过（2026-11-29 实跑）：`test_ladder.py` 33（假网关 SSE + 假 claude / yt-dlp 跑真 `bin/v2o`）、`test_lint.py` 33、`test_guard.py` 13、`test_fetch.py` 25、`test_runs.py` 8、`test_run.py` 3、`test_canary.py` 11、`test_gateway.py` 6、`test_card.py` 2、`test_exit_codes.py` 3。

## 4. 前五轮建议的处理（不必再提）

| 轮 | 建议 | 结果 |
|---|---|---|
| 1 | 关推理 / 失败分流 / 两层守卫 / 换掉字数门槛 / 无工具提示词 / ground 缺陷 / 近形人名 | ✅ |
| 1 | 流式提前掐断；长视频先出提纲 | ⏸ 关推理后 0 失控；3.5 小时单次已覆盖 |
| 2 | 错误分类、Claude 去目录权限、字幕完整性检查、时间戳核对、覆盖定标、知识点下限、测试补齐、主控迁 Python | ✅ |
| 2 | 向量检索做跨语言引用保真；近形人名改 SymSpell | ⏸ 收益未证 |
| 3 | 单条 400 卡死收件箱；Claude 工具面收紧；注入测试 L0 / L1；结构化埋点；字幕来源降级；定标留出验证；块级深度指标 | ✅ |
| 3 | L2 注入成功率统计；第二轮修订 | ⏸ 权限层已拦 / 拒绝 26/27 是「没有改善」 |
| 4 | 云凭证白名单；`gateway_reject`；被拒重写上限 1 次；漂移按时长分桶比密度；`V2O_LLM_CTX` 默认值；限流退避、`fetch_cookie`、ASR 分块续转 | ✅ |
| 4 | 块间近重复率、每块锚点下限；用字幕特征判叙事类 | ✗ 第五轮评审已撤回 |
| 5 | #1 canary 冻结基线 + 对数比值单侧判定 | ✅ σ 实测比评审假设小，每批 3×2 就够，不需要 10–12 次 |
| 5 | #2 抓取失败归类留证、bot_check 不算 cookie、去 `--no-warnings`、版本落后提示 | ✅ 另加永久失败不再重试 |
| 5 | #3 网关只做可见性 | ✅ 连通预检 + `v2o gateway` + status；没改用 `probe()`：鉴权 / 模型名错误已由 v2o_llm 退出 7 整批暂停 |
| 5 | #8 退出码登记表 + 扫描测试；#9 外发核对、stats 标来源 | ✅ 外发核对修了笔记名被空格切碎、本机路径外发两处 |
| 5 | #5 长视频分段 | ✗ ≥90 分钟仅 4% |
| 5 | #4 配对多模型比较；#6 窗口独有词最小召回；#7 叙事频道清单；收件箱积压天数 | ⏸ 等候选模型 / 先跑 AUC 实验 / 需用户维护 / 收件箱条目没有加入日期 |
| 1–4 | 多模型筛选；剩余重构（`Finding` 结构、`llm_client`） | ⏸ |

## 5. 这一轮想听意见的问题

1. **审第五轮的新代码**（第 2 节 ★）：`v2o_canary.report()` 的统计推导（尤其 SE 里中位数方差那一项、两项指标各用 1.96 的多重比较）、`v2o_fetch.classify()` 的类别顺序和正则（会不会把别的错误误归成 age_or_member 而永久不重试）、`v2o_gateway` 只看连通是否够、`test_exit_codes.py` 的扫描有没有漏网写法。
2. **canary 建基线期间是盲区**：rebase 后要 3 次 `v2o canary`（每条 5 次成功）才恢复判定。这期间模型若被替换就发现不了。有没有更好的做法，比如 rebase 时保留旧基线做「新旧基线差异」检查，或者 rebase 前强制先跑一批对照？
3. **会员专属视频该在更早的地方挡住**：这 9 条已不在收件箱里，来源无法核实；会员视频最可能经合集 / 博主名录导入（`v2o -s`）批量进来。`yt-dlp --flat-playlist` 的条目里有没有可靠字段（如 `availability: subscriber_only`）可以在导入收件箱时就跳过？B 站的充电专属有没有对应字段？
4. **免费上游的数据去向**：hy4 是经 new-api 转发的免费模型，上游可能保留或用于训练提示词。发出去的是公开视频字幕、元数据、同频道笔记名。还有哪些字段值得剔除？有没有一个低成本的办法核对上游政策并在配置里显式记录？
5. **深度指标实验设计**（第五轮 #6）：打算用 37 篇 Claude 笔记作好样本，「每块只留一句」「灌水到同字数」两种浅化作差样本，算窗口独有词最小召回的 AUC，<0.8 放弃。差样本的构造是否公平？中英混合字幕怎么处理？
6. **叙事类判定**：现在靠模型写不写免责声明，漏 1/7。频道清单要用户维护。有没有不需要维护、也不靠字幕特征的第三种办法？
7. **其他盲点**：任何前五轮没提、你认为影响最大的问题。

## 6. 目录

```
README.md                 简介、用法、测试
docs/REVIEW.md            本文
docs/ROADMAP.md           五轮建议的核实、排期与每阶段证据（开头有总览）
SKILL.md                  完整流程（第 2.5 节是引擎、退出码与开关的权威说明）
REPO.md                   GitHub 仓库 → 笔记的流程（r2o_*）
bin/v2o                   入口（bash）：参数、收件箱、锁、stats、canary、gateway
scripts/
  v2o_run.py              处理阶梯：查重 → 网关预检 → 抓取 → hy4 → Claude 兜底；写 runs.jsonl
  v2o_gateway.py          网关存活检查与 detached-run 拉起
  v2o_llm.py              hy4 执行器：任务卡 / 起草 / 质检 / 修订 / 整理 / 修错 / 流式 / 探针 / 退出码
  v2o_lint.py             质检：啰嗦 / 覆盖与深度 / 引用 / 事实；trim_links、fix_title
  v2o_fetch.py            抓取：来源降级、完整性检查、限流退避、失败归类、ASR 分块续转
  v2o_finalize.py         硬校验 + Canvas 布局 + 写入 vault
  v2o_runs.py             运行记录：record / stats / last / backfill / revise 被拒原因统计
  v2o_canary.py           固定视频重跑 hy4，冻结基线 + 对数比值单侧判定；rebase
  v2o_bench.py            hy4 回归评测；v2o_calib.py 质检门槛验证；v2o_ui.py 终端进度
  v2o_dedupe.py / v2o_inbox.py / v2o_series.py / r2o_fetch.py / r2o_finalize.py
references/prompt-llm.md  hy4 用的任务说明（写作规则改这份）
references/playbook-agent.md  Claude 兜底的作业手册
references/exit_codes.tsv 退出码唯一登记表
tests/                    test_ladder / test_lint / test_guard / test_fetch / test_runs / test_run / test_canary /
                          test_gateway / test_card / test_exit_codes / canary_claude（付费，手动）/ fixture/
```
