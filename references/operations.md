# v2o 运维手册（不自动加载）

> 本文件给人 / 运维 agent 看。执行一次笔记任务时**不需要读**；只有用户问到收件箱、合集、引擎、网关、canary、统计，或要排查 / 修改 v2o 本身时才读。
> 内容从旧版 SKILL.md 原样迁出（见 `SKILL.md.bak`），只把退出码改写成「脚本:码」形式，并给带日期的平台断言加了核实提示。
> 退出码一律写成 `fetch:5`、`finalize:5`、`llm:8` 这种带脚本前缀的形式，不要裸写数字。

## 1. 抓取细节（v2o_fetch.py）

字幕来源按顺序降级：yt-dlp 字幕 → Agent Reach（仅 B 站）→ 本地 ASR（mlx_whisper）。每个来源的产出都要过完整性检查（覆盖不到时长的 80%、起点过稀、倒序超过 5% 都算不合格），不合格就换下一个来源；不合格的字幕不会写进缓存。
yt-dlp 遇到 412/429/567 限流时自动指数退避重试（默认最多 3 次，从 20 秒起，带抖动；`V2O_FETCH_RETRIES`、`V2O_FETCH_BACKOFF` 可调）。本地 ASR 按 10 分钟分块转写（`V2O_ASR_CHUNK`），每块的结果存进 `$W/asr_chunks/`，中途失败或被中断后重跑，只转写还没完成的块；已下载的 `audio.m4a` 会直接复用。
`fetch:3` = 所有来源都没有合格字幕（stderr 逐个列出原因）；`fetch:4` = 下载失败（提示用户在 `~/.config/v2o/config.sh` 设 `V2O_COOKIES_BROWSER=chrome`）；`fetch:5` = cookie 问题（B 站 SESSDATA 已过期，或 cookie 无效、站点要求登录），记为 `fetch_cookie`，提示用户重新导出 `V2O_COOKIES_FILE` 或运行 `agent-reach login bilibili`。cookie 过期本身不会拦下抓取，因为公开视频不登录也能抓；只有最终失败时才归到 cookie。yt-dlp 失败时按 stderr 归类（先只看 ERROR 行，没有 ERROR 行才看全部），写进 `runs.jsonl` 的 `fail_class` / `fail_line`（截断到 200 字，去掉 cookie 值和家目录）：`rate_limit`、`bot_check`（YouTube「确认不是机器人」，不算 cookie）、`age_or_member`（会员专属 / 年龄限制）、`private`（私享，补 cookie 可能能抓）、`unavailable`、`extractor_broken`、`network`、`cookie`、`other`；`bot_check` / `extractor_broken` 时若 yt-dlp 版本落后 30 天以上提示升级。`age_or_member`、`unavailable` 大概率是永久失败：原因加「永久失败：」前缀，收件箱里同一条**连续两次**都是这个前缀才记满、不再自动重试；`v2o retry [链接]` 清掉失败标记。合集 / 名录导入（`v2o -s`）时，yt-dlp 扁平列表 `availability` 为 subscriber_only / premium_only / needs_auth / private 的条目直接跳过（字段缺失不等于公开，抓取时归类仍兜底；B 站扁平列表没有对应字段）。`v2o stats` 列出各类别和例句。全部退出码登记在 `references/exit_codes.tsv`。失败就跳过该链接，继续下一个。

## 2. 平台特例

> ⚠️ 以下是带日期的平台行为断言，需定期核实（记录 `verified_at`）；过期会导致模型做出错误回退。

> **Bilibili 特有**：2026-10 起新页面不再提供 `window.__INITIAL_STATE__`，`yt-dlp` 即使最新版也可能解析失败。curl/ffmpeg 直接下 CDN 会收到 403，浏览器里的 `fetch`/`XHR` 也无法跨域导出流；此时必须用户手动提供本地媒体文件。

> **B 站备用来源（Agent Reach）**：`v2o_fetch.py` 在 yt-dlp 取不到 B 站元数据或字幕时，自动改用 Agent Reach 自带的 bili-cli（`~/.agent-reach/tools/bili-cli`，沿用它的登录态），顺序是 yt-dlp 字幕 → Agent Reach 字幕 → 本地 ASR。字幕需要登录：让用户自己运行 `agent-reach login bilibili` 扫码，不要代为登录。YouTube 不走这条路（Agent Reach 底层同样是 yt-dlp，限流一起限）。

## 3. 去重细节

`v2o` 的直接处理、`add`、`inbox` 和 GitHub 仓库链接都会在抓取前查重，查重范围是 `V2O_DEDUPE_DIR`（未设置时用 `V2O_VAULT`）。视频按链接和原标题比对，仓库只按链接比对；`v2o_finalize.py` 写入前再按笔记标题查一次。命中时提示重复并跳过，不写入；finalize 以 `finalize:5` 结束，这不是校验错误，不要改标题重试。
在对话里处理时，抓取前先运行 `python3 $SKILL/scripts/v2o_dedupe.py "<URL>" "${V2O_DEDUPE_DIR:-$V2O_VAULT}"`：有输出就告诉用户已有哪篇笔记，并跳过该链接。用户明确要重做时用 `v2o --force`，或给 finalize 设 `V2O_FORCE=1`，结果另存为 ` (2)`。

## 4. 合集追加

`v2o -s '<合集链接>'`（同 `v2o series`）列出清单，把新视频放进收件箱，不下载也不调模型；之后用 `v2o inbox` 处理。第一次取清单前 10 条并记录全部视频（`--limit N` 改数量，`--all` 全部导入），之后只追加清单里新出现的视频。不写链接时检查博主名录 `V2O_CREATORS`（默认是收件箱同目录的 `creators.md`，一行一个链接，删除即停止跟进，行首加 `#` 暂停）；写链接时成功后自动加入名录，`--limit 0` 只建基线。状态在 `~/.config/v2o/series.json`。合集视频只按链接查重，不按标题，避免把同名的不同集误判为重复。
支持 B 站合集和系列链接、YouTube 频道 `/videos` 与播放列表。B 站 UP 主主页未登录时常被风控返回 412，需要在 `config.sh` 设置 `V2O_COOKIES_FILE`，指向含 `SESSDATA` 的 Netscape 格式文件；主页只读最新 30 条，遇 412 自动重试。cookie 失效后重新导出并覆盖该文件。

## 5. 引擎（无头 `v2o` 命令）

处理阶梯在 `scripts/v2o_run.py`（`bin/v2o` 只做参数解析、收件箱和锁）：查重 → 抓取 → hy4 起草 → 按退出码分流到 Claude 兜底。视频默认 `V2O_ENGINE=hy4`；`V2O_ENGINE=claude` 只用 Claude；仓库链接始终用 Claude。

**hy4 这一级**（`scripts/v2o_llm.py`，经 new-api 网关，key 放 `~/.config/v2o/llm.key`）：
1. 起草：任务卡 = `references/prompt-llm.md` + 输出协议 + 同频道笔记名 + ctx + 整份字幕；流式，`reasoning_effort: "none"`；没按协议输出就重试一次。
2. 质检（`v2o_lint.py`，确定性）：
   - 啰嗦：「补充」超过 15 处、套话、近似重复句、每节 callout 超额。
   - 覆盖与深度：每 10 分钟至少 1 个知识点；连续无引用不超过 8 分钟；知识点数 ≥ min(25, 14 + 0.05×分钟, 分钟)；知识点块字数中位数 ≥ 80。
   - 事实与引用：数字按数值比较、外文按词比较、近形音译人名；时间戳必须是字幕行首（±5 秒；网关稿进门先把 5–30 秒的偏差吸附到最近行首，`V2O_SNAP_TOL` 调，记在 llm_log 的 `snap_ts`）；知识点里的数字和外文词至少一半落在所引时间前 2 分钟到后 6 分钟内。
3. 修订：有问题时做一轮修订。守卫分两层：先硬保留（时间戳 ≥95%、双链 ≥90%、知识点标题 ≥90%、字幕里的数字 ≥95%、正文不少于 min(1500, 草稿的 60%)），再要求确有改善；不满足就保留草稿。
4. 确定性整理（每次 finalize 前）：双链超过 30 个裁到 25；Canvas 每模块最多 6 个知识点、删掉悬空关系；叙事类笔记（正文有「不是已核实事实」声明）的标题补成以「叙事拆解」结尾。
5. finalize 硬校验，失败把报错回喂 hy4 修错，最多 2 轮。

**`v2o_llm.py` 退出码与去向**（下表的码均指 `llm:N`）：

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

**Claude 兜底的权限**：以 `--restricted --permission-prompts none` 运行，不给 `--add-dir`。文件工具只能用在工作目录 `$W` 里；Bash 只放行 finalize 一条命令；skill 文档以只读副本放在 `$W/_skill/`，vault 笔记名清单放在 `$W/vault_index.txt`；环境变量里名字含 KEY/TOKEN/SECRET/COOKIE 等的被剔除，只按精确名单保留 Claude 自己登录要用的 `ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`CLAUDE_CODE_OAUTH_TOKEN`；云凭证（`AWS_*`、`GOOGLE_APPLICATION_CREDENTIALS`）只在设置了 `CLAUDE_CODE_USE_BEDROCK` / `CLAUDE_CODE_USE_VERTEX` 时保留；`V2O_CLAUDE_BUDGET` 是单次预算上限（默认 2 美元，`off` 关闭）；同一批（`bin/v2o` 的一次运行）连续 `V2O_CLAUDE_STREAK`（默认 3）条都走到 Claude 重写就暂停整批（`claude_streak`），0 关闭。子进程超时：抓取 `V2O_FETCH_TIMEOUT`（900 秒）、hy4 整条 `V2O_LLM_TIMEOUT`（3600）、单次 Claude `V2O_CLAUDE_TIMEOUT`（1800）；超时或命令不存在时写明原因，hy4 异常退出按内部错误暂停，不回退 Claude。Ctrl-C 退出 130，整批按暂停处理。**并发**：同一时间只运行一个 v2o，`bin/v2o` 的收件箱 / 合集 / 直接处理入口共用一把锁。真实 Claude 金丝雀测试见 `tests/canary_claude.py`（会花少量额度）。

**网关预检**：视频链接在查重之后、抓取之前先查一次网关（`scripts/v2o_gateway.py`，GET `/api/status`，5 秒超时）：返回 new-api 的形态（`success` 为真、`data.system_name` 存在）才算在线；连不上，或端口上是别的服务，都记 `gateway_down` 暂停整批，不抓字幕，提示「在 Terminal.app 里运行 `v2o gateway start`」。鉴权、模型名、5xx、限流仍按上表分流。`v2o gateway stop` 只停由 start 拉起的 detached-run 任务（发 Ctrl-C 正常退出），别处起的不碰。**外发数据**：任务卡不含 ctx 的本机路径 `work`；`V2O_LLM_DATA_POLICY` 没记录时也不发 `focus` 和同频道笔记名（`V2O_LLM_SHARE_VAULT_NAMES=1/0` 可单独覆盖；对不上文件名的 `[[概念]]` 由 finalize 在本机按宽松匹配对齐已有笔记）；字幕在任务卡里用 `<<<TRANSCRIPT_BEGIN/END>>>` 围起来并声明是不可信数据；finalize 确定性拒收可执行内容（dataviewjs/dataview、Templater、`<script>`、`<iframe>`、`javascript:`、事件属性）（hy4 上游是 new-api 渠道 hermes.nous.portal → inference-api.nousresearch.com，数据政策未核对）。`v2o canary` 开跑前同样预检，离线时退出 6，不跑评测、不写历史。`v2o status` 显示网关状态。`V2O_GATEWAY_DOWN=claude` 时跳过预检。
`v2o gateway start` 用 `~/.agents/bin/detached-run` 在独立 tmux 会话里以 `PORT=<V2O_LLM_BASE 的端口> ./new-api` 拉起网关（目录 `V2O_GATEWAY_DIR`，必须配置；任务名 `V2O_GATEWAY_JOB`，默认 new-api），最多等 30 秒确认上线。要比 Claude 会话活得久，请在 Terminal.app 里运行；运行期间 detached-run 用 `caffeinate -is` 阻止系统休眠。不用 launchd：launchd 作业没有「文稿」目录权限。

**结果信号**：视频笔记写入成功后自动记快照（`$V2O_CACHE/outcome/`、`outcome.jsonl`）。`v2o outcome` 比对 vault 现状：没动 / 小改 / 大改（行级改动 >30%）/ 挪了 / 改名（按 frontmatter `source` 找回）/ 删了 / status 变了；`v2o rate <笔记名> good|bad [备注]` 想标才标；`v2o outcome init` 给已有笔记补基线。

**记录与观测**：每版草稿存进 `$W/drafts/`，过程记在 `$W/llm_log.json`，`result.json` 的 `engine` 字段标明实际引擎。每条链接的终态追加一行到 `$V2O_CACHE/runs.jsonl`（原因码、成功路径、各阶段耗时、初稿指标、修订守卫数值；`V2O_RUNS=0` 关闭），`v2o stats [--days N]` 汇总；质量漂移按时长分桶（<30 / 30–90 / ≥90 分钟）比较每分钟知识点、每个知识点的字数、每小时事实问题，每桶满 20 条实跑才比较。`v2o canary` 用 3 条固定缓存视频（`V2O_CANARY_IDS`）各重跑 2 次（`V2O_CANARY_RUNS`），**固定一个模型**（`V2O_CANARY_MODEL` > `V2O_LLM_MODEL` > `V2O_LLM_MODELS` 链头），不随链降级切换——否则冷却 / bench 降级会被误报成模型退化；和**冻结基线**比较：基线是最近一次 rebase 之后每条视频最早的 10 次成功，每条满 8 次才判定；主指标是知识点：本批 log(值 / 基线中位数) 的均值低于 −t(df)·SE 才告警（单侧 5%，df = 基线次数 − 视频数），字数只展示；σ 超过 0.25 时提示功效不足、建议加跑。退出码非 0、模型名变了也告警。有意改了模型 / 提示词 / 质检规则后运行 `v2o canary rebase --run [原因]`：重设并立刻跑满 8 轮建新基线；建基线期间若本批降到旧基线的 60% 以下仍告警；新基线建好后报告新旧基线之比，低于 75% 提醒确认（防止 rebase 接受了退化的模型）。历史在 `$V2O_CACHE/canary.jsonl`，网关不可用时不跑。`v2o status` 还显示数据政策、网关、最近一次实跑 / 成功、收件箱积压（条目没有日期，用收件箱文件的修改时间近似）。终端里逐阶段显示进度，`~/.local/share/v2o/venv` 装了 rich 就原地刷新；定时任务只写日志。

**常用开关**：`V2O_LLM_PROMPT` slim（默认）/ full；`V2O_LLM_REASONING` none（默认，A/B 实测快 3.4 倍、0 失控）/ retry / high；`V2O_LLM_MAX_TOKENS`（32000）、`V2O_LLM_READ_TIMEOUT`（120 秒）、`V2O_LLM_TOTAL_TIMEOUT`（900 秒）、`V2O_LLM_CTX`（模型上下文 token 数，默认 520000：实测 hy4 接受 52.4 万 token 输入；设 0 关闭预估）。

**改动后怎么验证**：
- `python3 tests/test_ladder.py`（假网关 + 假 claude 跑真 `bin/v2o`，需能绑定本地端口）、`test_lint.py`、`test_guard.py`、`test_fetch.py`、`test_runs.py`、`test_run.py`、`test_canary.py`、`test_gateway.py`、`test_card.py`、`test_exit_codes.py`、`test_series.py`、`test_outcome.py`，都不联网、不花额度。
- 改提示词或阈值：`scripts/v2o_bench.py <输出目录> <缓存id>…` 用缓存字幕回归对比（只调 hy4，写临时 vault）。
- 改质检规则：`V2O_VAULT=… python3 scripts/v2o_calib.py [hy4 笔记目录…]` 用 vault 里的 Claude 笔记做交换对照、时间切分留出、分层通过率和浅化削弱。

## 6. 模型链与自动降级（v2o_llm.py）

- **配置**：`~/.config/v2o/config.sh` 里设 `export V2O_LLM_MODELS="模型A,模型B@200000,模型C"`，按优先级排列；`@数字` 是这个模型的上下文上限（不写用 `V2O_LLM_CTX`）。
- **固定单个模型**：设了 `V2O_LLM_MODEL` 就只用它，不重排、不跳过（评测 `v2o_bench`、canary 用）。
- **失效后怎么处理**：不剔除，降到链尾并冷却；冷却期过了自动回原位。状态记在 `~/.config/v2o/models.json`。

| 失败 | 判定 | 冷却 | 本条怎么办 |
|---|---|---|---|
| 404 / 422 / 正文含「free period has ended」「isn't included」等 | `gone` | 7 天（`V2O_LLM_COOL_GONE`） | 换下一个模型 |
| 429 退避后仍失败、上游 5xx、两次 400 且探针 5xx | `busy` | 1 小时（`V2O_LLM_COOL_BUSY`） | 换下一个模型 |
| 两次起草都没按协议输出 | `protocol` | 累计 `V2O_LLM_PROTOCOL_STRIKES`（默认 2）次后冷却 1 天 | 换下一个模型；原始输出存 `drafts/*-raw*.txt` |
| 超过该模型上下文、两次 400 且探针正常 | `item` | 不降级 | 换下一个模型 |
| 401/403、缺 key、网关连不上 | — | — | 照旧：`llm:7` / `llm:6` 整批暂停（换模型也没用） |

- **全部模型都失败时的退出码**：有 `item` → `llm:8`；有 `protocol` → `llm:1`（都交给 Claude 重写）；全是 `gone` → `llm:7`；其余 → `llm:6`（后两种整批暂停）。
- **查看 / 重置**：`v2o models` 看每个模型的状态、降级原因和上次成功时间；`v2o models reset [模型…]` 清除记录。
- **记录**：`llm_log.json` 里的 `model` 是实际用到的模型，`failover` 是本条换过的模型和原因，`demoted` 是开跑时已被降级的模型；`result.json` 的 `engine` 也是实际模型。
