# v2o 评审包（第七轮）

> 请先读本文，再按需看源码（`bin/`、`scripts/`、`references/`、`tests/`）。
> 前六轮评审共约 59 条建议，都已逐条核实、实测，然后落地或有依据地暂缓。过程与证据见 [docs/ROADMAP.md](ROADMAP.md)，开头有总览，文末是第六轮。
> 这一轮想要的是**前六轮没覆盖到的**、具体可执行的建议：改哪个文件的哪段逻辑、为什么、怎么验证。第 4 节里已经处理过的事请不要重复；如果认为某条「暂缓」或「不做」的判断错了，请给出反驳的数据或推理。
> **评审原则（2026-11-29 起）**：只在真实运行记录里实际观察到的问题才加检查；请优先提「怎么让真实使用量和结果信号涨起来」的建议，少提新的质检规则。
> 第六轮改动的代码在第 2 节标 ★，请优先审这些改动有没有引入问题，再回答第 5 节的问题。

## 1. 这是什么

`v2o` 是一个本地命令行工具。给它一个 YouTube / B 站链接，它抓取字幕，让大模型提炼成中文 Obsidian 知识笔记（frontmatter、callout、`[[双链]]`、可点击时间戳）和配套 Canvas，校验后写入 vault。

分工原则：**脚本做确定性的事，模型只写两个文件**（`note.md`、`canvas_spec.json`）。起草用免费网关模型 `tencent/hy4-flash:free`（下称 hy4，经本机 new-api 网关转发），Claude 只做兜底。

## 2. 现在的流程

```
入口   bin/v2o（bash）：参数、收件箱、合集、PID 锁（死锁自动回收）；★ v2o retry 清失败标记
       → scripts/v2o_run.py：处理阶梯，并把每条链接的终态写进 runs.jsonl
合集   ★ v2o_series.py：yt-dlp 扁平列表 availability ∈ {subscriber_only, premium_only, needs_auth, private} 的条目导入时跳过
查重   v2o_dedupe.py
预检   v2o_gateway.py：抓取前 GET /api/status；★ 必须是 new-api 形态（success + data.system_name）才算在线，
         端口被别的服务占用也当离线；离线就记 gateway_down、整批暂停、不抓字幕
       v2o gateway start（detached-run 拉起，PORT=3002）/ ★ stop（只停自己拉起的，发 Ctrl-C）
抓取   v2o_fetch.py：yt-dlp 字幕 → Agent Reach（仅 B 站）→ 本地 ASR；完整性检查；限流退避；ASR 分块续转
       失败归类 → runs.jsonl 的 fail_class / fail_line：★ 只看 ERROR 行（没有才看全部）；删掉 premium / 付费 /
         仅.*可见 等过宽词；private 单列（不算永久）；age_or_member / unavailable 加「永久失败：」前缀，
         ★ 收件箱连续两次才记满、不再重试
起草   v2o_llm.py：任务卡 = prompt-llm.md + 输出协议 + 同频道笔记名 + ctx + 字幕；ctx 不含本机路径 work；
         ★ V2O_LLM_DATA_POLICY 没记录时不发 focus（hy4 上游：new-api 渠道 → inference-api.nousresearch.com）
质检 / 修订 / 整理 / 写入 / 兜底：同第五轮（见 SKILL.md）
观测   ★ v2o outcome：写入时快照，之后看你有没有改 / 删 / 挪 / 复习；v2o rate good|bad
       runs.jsonl + v2o stats；v2o status（★ 数据政策、网关、最近实跑 / 成功、★ 收件箱积压：按文件修改时间近似）
       v2o canary：3 条固定视频各跑 2 次，冻结基线（rebase 后每条最早 10 次成功）
         ★ 基线满 8 次才判；主指标知识点：m < −t(df)·SE（单侧 5%），字数只展示；σ>0.25 提示加跑
         ★ rebase --run 立刻跑满 8 轮；建基线期间相对旧基线 <60% 告警；新基线 / 旧基线 <75% 提醒确认
退出码 references/exit_codes.tsv；★ tests/test_exit_codes.py 用 ast 扫描，动态退出码须 `# exit: a,b` 标注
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
| canary 波动 | 基线对数标准差：知识点 0.13–0.15，字数 0.09–0.11（每条 14–15 次） |
| canary 第五轮判定模拟 | 3×2、基线每条 10 次、两项各 1.96：σ=0.14 误报 5.5%、检出 −25% 100%、−15% 98%；σ=0.25 误报 5.1%、检出 −25% 98% |
| canary 首次真实告警 | 新版判定下知识点为基线 88%（告警线 89%），字数 96% 正常；每个知识点字数比基线高 3%–15%，与第三轮「知识点块字数下限」让知识点变少变长一致，用户判定为自身改动，已于 11-29 08:33 rebase。新基线还在建（第六轮起每条要 8 次） |
| 抓取失败真相 | 历史 9 条 YouTube 下载失败用新代码重抓：9/9 都是会员专属（「Join this channel…members-only」），不是限流、机器人验证或 yt-dlp 过旧 |
| 长视频占比 | 46 条有时长的记录里 ≥90 分钟只有 2 条（4%） |
| ★ 新 canary 判定模拟 | 3×2、基线每条 10 次、知识点单指标：σ=0.14 误报 5.1%、检出 −25% 99.6%、−15% 79.7%；σ=0.3 时 5.0% / 65.9% / 31.6% |
| ★ 会员视频可在导入时识别 | 历史 9 条会员失败所在频道，扁平列表最近 60 条：subscriber_only 25（含这 9 条全部）、NA 35 |
| ★ 退出码新扫描 | 抓出一个真实漏登记：`v2o_series.py` 的 `sys.exit(4 if failed else 0)` |
| 端到端 | 22 分–3.5 小时的中英文视频，经真实网关每条 35–85 秒 |

测试 193 个，全部通过（2026-11-29 第七轮修复后实跑，另加 `test_publish.py` 21、`test_series_hint.py` 7）；第六轮时为 159 个：`test_ladder.py` 34、`test_lint.py` 33、`test_guard.py` 13、`test_fetch.py` 28、`test_runs.py` 8、`test_run.py` 3、`test_canary.py` 15、`test_gateway.py` 8、`test_card.py` 3、`test_exit_codes.py` 3、`test_series.py` 3、`test_outcome.py` 8。

## 4. 前六轮建议的处理（不必再提）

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
| 6 | #1 classify 误判永久失败；#8 退出码 ast 扫描；#9 网关识别 + stop；#10 积压 | ✅ |
| 6 | #2 canary 基线 8 次 / t 分位数 / 知识点主指标；#3 rebase --run、盲区宽松判定、新旧基线对比 | ✅ 代价：σ=0.14 时 −15% 检出 98% → 80% |
| 6 | #4 导入时跳过 subscriber_only；#5 政策未记录时不发 focus | ✅ 上游是 Nous portal 不是 OpenRouter；政策本身待用户核对 |
| 6 | #6 深度指标 AUC 实验（自然负样本 + 对抗灌水 + 按语言分开 + 30 篇人工）；#7 `kind` 必填 + 一致性校验 | ⏸ 按评审设计另做 |
| 1–4 | 多模型筛选；剩余重构（`Finding` 结构、`llm_client`） | ⏸ |
| 7 | #1 publish 敏感扫描（关颜色、逐行解析、补密钥形态）；#2 白名单同步 + 符号链接即停；#6 远端有别处提交时停下；#8 `--prune` 只删本机发布过的、每个测试文件必须真跑用例 | ✅ |
| 7 | #3 网络 / 限流整批暂停不记失败、status 显示出局；#4 收件箱与抓取缓存原子写入、命中缓存核对 meta.json / transcript.md；#9 排除保留合集标记 + `v2o unskip` | ✅ |
| 7 | canary、outcome 相关建议 | ⏸ 暂缓；历史不重写 |

## 5. 这一轮想听意见的问题

1. **审第六轮的改动**（第 2 节 ★）：classify 只看 ERROR 行后，会不会漏掉 yt-dlp 只在 WARNING 里给出原因、ERROR 行很笼统的情况？「连续两次永久失败」在收件箱里靠上一次标记的前缀判断，有没有绕过或误记的路径？`v2o gateway stop` 发 Ctrl-C 给 tmux 会话里的 `caffeinate … | tee` 管道，会不会只停了 tee 而网关还在？
2. **canary 的主指标取舍**：改成知识点单指标后 −15% 的检出从 98% 降到 80%（字数波动其实更小）。有没有既不被灌水刷、功效又高的组合，比如「知识点 × 每点字数下限」或两项的 Hotelling / 合并 z？
3. **会员视频识别的边界**：扁平列表 `availability` 只在 YouTube 有；B 站充电专属只在单视频路径里。导入后、抓取前要不要对 B 站做一次轻量单视频探测？代价和收益怎么算？
4. **上游数据政策**：hy4 经 Nous portal（inference-api.nousresearch.com）。用户核对政策时应该看哪几项？政策允许训练时，除了 focus，还有什么值得剔除？
5. **深度指标实验**（按第六轮 #6 的设计）：自然负样本只有修订被拒的 27 稿和 kp_shallow 告警稿，量够吗？30 篇人工标注怎么抽样才不偏？
6. **`kind` 必填字段**（第六轮 #7）：改提示词会影响全部输出，A/B 怎么设计最省（只看 kind 与声明一致率，还是连质量一起比）？
7. **结果信号怎么用**：`v2o outcome` 现在跟踪 42 篇。改动比例、删除、status 变化，哪些能当「质量差」的自然负样本、哪些只是整理习惯？攒到多少才足以回头校准质检门槛？
8. **其他盲点**：任何前六轮没提、你认为影响最大的问题。

## 6. 目录

```
README.md                 简介、用法、测试
docs/REVIEW.md            本文
docs/ROADMAP.md           六轮建议的核实、排期与每阶段证据（开头有总览）
SKILL.md                  完整流程（第 2.5 节是引擎、退出码与开关的权威说明）
REPO.md                   GitHub 仓库 → 笔记的流程（r2o_*）
bin/v2o                   入口（bash）：参数、收件箱、锁、stats、canary、gateway、retry
scripts/
  v2o_run.py              处理阶梯：查重 → 网关预检 → 抓取 → hy4 → Claude 兜底；写 runs.jsonl
  v2o_gateway.py          网关识别（new-api 形态）、detached-run 拉起与停止
  v2o_llm.py              hy4 执行器：任务卡 / 起草 / 质检 / 修订 / 整理 / 修错 / 流式 / 探针 / 退出码
  v2o_lint.py             质检：啰嗦 / 覆盖与深度 / 引用 / 事实；trim_links、fix_title
  v2o_fetch.py            抓取：来源降级、完整性检查、限流退避、失败归类、ASR 分块续转
  v2o_finalize.py         硬校验 + Canvas 布局 + 写入 vault
  v2o_runs.py             运行记录：record / stats / last / backfill / revise 被拒原因统计
  v2o_canary.py           固定视频重跑 hy4，冻结基线 + 对数比值单侧判定；rebase
  v2o_bench.py            hy4 回归评测；v2o_calib.py 质检门槛验证；v2o_ui.py 终端进度
  v2o_series.py           合集 / 名录导入，跳过受限视频
  v2o_inbox.py            收件箱：list / done / fail（两次永久失败才记满）/ retry / age
  v2o_dedupe.py / r2o_fetch.py / r2o_finalize.py
references/prompt-llm.md  hy4 用的任务说明（写作规则改这份）
references/playbook-agent.md  Claude 兜底的作业手册
references/exit_codes.tsv 退出码唯一登记表
tests/                    test_ladder / test_lint / test_guard / test_fetch / test_runs / test_run / test_canary /
                          test_gateway / test_card / test_exit_codes / test_series / canary_claude（付费，手动）/
                          fixture/（含 fail_lines.tsv 失败归类回归样本）
```
