#!/usr/bin/env python3
"""v2o 夜跑模型效能 bench：在真实视频上把免费模型和基线（Nemotron 550B）逐项比，出「擅长 / 掉链子」报告

基线不单独跑（2026-12-03 主人要求）：Nemotron 是日常主力，它在真实处理视频时留下的网关初稿
（$V2O_CACHE/<视频>/drafts/*-draft.md，v2o_llm 起草成功即存、修订和 Claude 修稿之前的那版）直接当基线；
候选模型夜里在同样的视频上再跑一遍，同样取网关初稿，同口径对比。可用基线少于 3 条时不跑。

全自动、无人介入：由 agent-vault/bin/night.py 每轮（约 10 分钟）调一次 tick。
  tick 只在 夜窗（23:00–07:00 或夜跑开关）+ v2o 没在跑 + 收件箱和当夜队列都处理完 + 施工卡都做完 时才动；
  每次只跑「1 条视频 × 1 个模型」（后台子进程，跑完即退，不常驻），状态可续，07:00 后不开新条目。

用法: v2o_nightbench.py tick [--agent-inbox DIR] [--now] [--fg]
        --now 忽略夜窗与空闲判断（手动验证用，仍受互斥锁约束）；--fg 前台跑完这一条再返回
      v2o_nightbench.py status | report | set
数据: $V2O_STATE/nightbench/  set.json（当前可用基线里挑出的候选集；每个挑战者开跑时按它定下自己的集合，整轮固定）、
      state.json、baseline/<视频>/（draft.md、row.json）、runs/<模型>/<视频>/（drafts/、llm_log.json、row.json）、
      latest.json（给模型链读取）；报告写到 $V2O_VAULT/_v2o/模型效能报告.md（_v2o 目录不进双链索引、不参与查重）
配置: V2O_NB_BASELINE（默认 nvidia/nemotron-3-ultra-550b-a55b:free）、V2O_NB_BASELINE_ALIASES（网关返回的别名，逗号分隔）、V2O_NB_SET_SIZE（12）、V2O_NB_ITEM_TIMEOUT（2400 秒）、
      V2O_NB_RECHECK_DAYS（14）、V2O_NB_MODELS（逗号分隔：只评这些候选，不自动发现）
"""
import datetime, fcntl, glob, json, os, re, shutil, statistics, subprocess, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from v2o_lint import body_of, kp_blocks, kp_chars_median, lint, load_work  # noqa: E402

BASELINE = os.environ.get("V2O_NB_BASELINE", "nvidia/nemotron-3-ultra-550b-a55b:free")
BASE_ALIASES = [x.strip() for x in os.environ.get("V2O_NB_BASELINE_ALIASES", "").split(",") if x.strip()]
MIN_BASE = 3                   # 可用基线少于这么多条就不跑（等日常使用积累）
SET_SIZE = int(os.environ.get("V2O_NB_SET_SIZE", "12") or 12)
ITEM_TIMEOUT = int(os.environ.get("V2O_NB_ITEM_TIMEOUT", "2400") or 2400)
RECHECK_DAYS = float(os.environ.get("V2O_NB_RECHECK_DAYS", "14") or 14)
MIN_TRANSCRIPT = 3000          # 字幕少于这么多字的视频不进集（太短看不出差别）
MAX_MIN = 150                  # 超过 150 分钟的不进集（一条要跑太久）
LONG_MAX, CHANNEL_MAX = 3, 2   # 集里长视频（≥60 分钟）最多几条、同一频道最多几条
PROTO_STREAK_MAX = 3           # 连续几条不按协议输出就提前结束评测（作为短板证据）
BETTER, WORSE = 0.15, -0.15    # 相对基线的平均差（-1..1）超过 +0.15 记「擅长」，低于 -0.15 记「掉链子」
INBOX = os.environ.get("V2O_INBOX", "")
FIXED = [x.strip() for x in os.environ.get("V2O_NB_MODELS", "").split(",") if x.strip()]
PAID_FILE = os.path.expanduser(os.environ.get("V2O_PAID_MODELS", "").strip())
BENCH_FILE = os.path.expanduser(os.environ.get("V2O_BENCH_RESULTS", "").strip())
NONTEXT = ("sora", "tts", "whisper", "embed", "image", "dall", "flux", "rerank", "audio-", "speech", "moderation")

# 选题热度权重（主人要求：观看/点赞/评论/转发/收藏投币 + 点赞率/分享率 + 上线时间新鲜度）。
# 各指标 log1p 后在「同平台」候选里取分位（0–1，YouTube 与 B 站量级不同不直接比）；字段缺失记中位 0.5，不奖不罚。
POP_W = {"views": 0.30, "likes": 0.20, "comments": 0.10, "shares": 0.10, "favs": 0.05, "like_rate": 0.15, "share_rate": 0.10}
FRESH_FLOOR, FRESH_TAU = 0.7, 365  # 新鲜度系数 = 0.7 + 0.3·exp(-上线天数/365)；没有日期记同平台中位
DOMAINS = [  # (领域, 关键词)：标题命中记 2 分，频道/简介命中记 1 分；都没命中归「其他」
    ("技术/AI", ["ai", "gpt", "llm", "模型", "编程", "代码", "python", "agent", "人工智能", "芯片", "机器学习", "claude",
               "openai", "开源", "github", "算法", "软件", "科技", "程序", "deepseek", "nvidia", "coding"]),
    ("财经", ["股", "投资", "经济", "金融", "美元", "基金", "财报", "估值", "利率", "通胀", "比特币", "crypto", "stock",
            "invest", "market", "economy", "finance", "房价", "理财", "关税"]),
    ("历史人文", ["历史", "王朝", "战争", "文化", "哲学", "宗教", "古代", "history", "philosophy", "文明", "帝国", "人物"]),
    ("科学", ["物理", "化学", "生物", "宇宙", "量子", "等离子", "科学", "physics", "science", "医学", "健康", "大脑",
            "能量", "plasma", "天文", "基因"]),
    ("访谈对谈", ["访谈", "对谈", "采访", "对话", "podcast", "interview", "播客", "episode", "圆桌", "专访"]),
]

# (键, 名字, 方向 +1 越大越好 / -1 越小越好, 分母下限)
DIMS = [("protocol", "守协议", 1, 1), ("coverage", "时段覆盖", 1, 0.5), ("points", "知识点数", 1, 5),
        ("depth", "知识点深度", 1, 40), ("ground", "事实锚定问题", -1, 3), ("verbose", "重复/套话", -1, 3),
        ("fin_rounds", "finalize 轮数", -1, 1), ("issues", "残留问题", -1, 2), ("secs", "耗时", -1, 30)]
QUALITY = [d for d in DIMS if d[0] != "secs"]  # 综合分不算速度，速度单列


def state_root():
    st = os.environ.get("V2O_STATE") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "v2o")
    return os.path.join(st, "nightbench")


def cache_dir():
    return os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))


def slug(m):
    return re.sub(r"[^\w.-]+", "_", m)


def load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(p + ".tmp", p)


def night_key(now):
    return (now - datetime.timedelta(hours=7)).date().isoformat()  # 07:00 前算前一晚（与 v2o_feed 一致）


def _mkey(name):
    """模型名归一：去厂商前缀、:free / -free 后缀、大小写——网关返回名常与请求名不同。"""
    n = (name or "").strip().lower().split("/")[-1]
    for suf in (":free", "-free"):
        if n.endswith(suf):
            n = n[: -len(suf)]
    return n


def is_baseline(name):
    return bool(name) and _mkey(name) in {_mkey(BASELINE), *(_mkey(a) for a in BASE_ALIASES)}


def runs_rows():
    st = os.environ.get("V2O_STATE") or os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "v2o")
    out = {}
    try:
        with open(os.path.join(st, "runs.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("id"):
                    out.setdefault(r["id"], []).append(r)
    except OSError:
        pass
    return out


def _ts(s):
    try:
        return datetime.datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0


def baseline_draft(W, runs=None):
    """真实运行留下的 Nemotron 网关初稿 → (路径, runs.jsonl 里对应的那行或 None)；没有则 None。
    只认 drafts/*-draft.md（起草成功即存，修订、finalize 修错、Claude 修稿/重写都在它之后）；vault 终稿一律不用。"""
    drafts = sorted(glob.glob(os.path.join(W, "drafts", "*-draft.md")), reverse=True)
    if not drafts:
        return None
    cid = os.path.basename(W.rstrip("/"))
    rr = (runs if runs is not None else runs_rows()).get(cid, [])
    match_run = lambda p: next((r for r in reversed(rr) if is_baseline(r.get("model"))
                                and _ts(r.get("ts")) >= os.path.getmtime(p) - 120), None)
    for p in drafts:  # 新版本：每份初稿旁边有 .meta.json，写明请求的模型和网关返回的模型
        meta = load(p[:-3] + ".meta.json", None)
        if meta and (is_baseline(meta.get("model")) or is_baseline(meta.get("served"))):
            return p, match_run(p)
    newest = drafts[0]
    if os.path.exists(newest[:-3] + ".meta.json"):
        return None
    # 旧版本没有元信息：只认最新一份，且本目录最近一次 llm_log 或 runs.jsonl 说是 Nemotron 写的
    log = load(os.path.join(W, "llm_log.json"), {})
    served = next((c.get("model") for c in reversed(log.get("calls", [])) if isinstance(c, dict) and c.get("model")), None)
    lp = os.path.join(W, "llm_log.json")
    if (is_baseline(log.get("model")) or is_baseline(served)) and os.path.getmtime(lp) >= os.path.getmtime(newest) - 5:
        return newest, match_run(newest)
    r = match_run(newest)
    return (newest, r) if r else None


# ── 视频集 ─────────────────────────────────────────────
def classify(ctx):
    title = str(ctx.get("title") or "").lower()
    rest = (str(ctx.get("channel") or "") + " " + str(ctx.get("description") or "")[:500]).lower()
    best, score = "其他", 0
    for name, kws in DOMAINS:
        s = sum(2 for k in kws if k in title) + sum(1 for k in kws if k in rest)
        if s > score:
            best, score = name, s
    return best


def bucket(minutes):
    return "短" if minutes < 15 else ("中" if minutes < 60 else "长")


def candidates(cache):
    """缓存里「有 Nemotron 基线初稿」且字幕够长的视频。"""
    out, runs = [], runs_rows()
    for d in sorted(glob.glob(os.path.join(cache, "*", "ctx.json"))):
        W = os.path.dirname(d)
        tp = os.path.join(W, "transcript.md")
        if not os.path.exists(tp):
            continue  # 仓库缓存等
        if not baseline_draft(W, runs):
            continue  # 没有 Nemotron 跑过的初稿：没有标尺
        ctx = load(d, {})
        try:
            with open(tp, encoding="utf-8") as f:
                chars = len("".join(f.read().split()))
        except OSError:
            continue
        mins = (ctx.get("duration_sec") or 0) / 60
        if chars < MIN_TRANSCRIPT or not mins or mins > MAX_MIN:
            continue
        cid = os.path.basename(W)
        meta = load(os.path.join(W, "meta.json"), {})
        out.append({"pop": pop_raw(meta, ctx), "id": cid, "title": ctx.get("title") or cid, "channel": ctx.get("channel") or "",
                    "minutes": round(mins, 1), "bucket": bucket(mins), "domain": classify(ctx),
                    "lang": (ctx.get("subtitle") or {}).get("lang") or "?", "platform": cid.split("-")[0],
                    "chars": chars})
    return out


def pop_raw(meta, ctx, today=None):
    """→ 原始热度指标（缺失为 None）。"""
    num = lambda *ks: next((meta[k] for k in ks if isinstance(meta.get(k), (int, float)) and meta[k] >= 0), None)
    v, l, sh = num("view_count"), num("like_count"), num("repost_count", "share_count")
    fav = None
    if num("favorite_count") is not None or num("coin_count") is not None:
        fav = (num("favorite_count") or 0) + (num("coin_count") or 0)
    day = None
    up = str(meta.get("upload_date") or "")
    if re.fullmatch(r"\d{8}", up):
        day = datetime.date(int(up[:4]), int(up[4:6]), int(up[6:]))
    elif isinstance(meta.get("timestamp"), (int, float)):
        day = datetime.date.fromtimestamp(meta["timestamp"])
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(ctx.get("published") or "")):
        day = datetime.date.fromisoformat(ctx["published"])
    age = ((today or datetime.date.today()) - day).days if day else None
    return {"views": v, "likes": l, "comments": num("comment_count"), "shares": sh, "favs": fav,
            "like_rate": (l / v) if v and l is not None else None, "share_rate": (sh / v) if v and sh is not None else None,
            "age_days": max(0, age) if age is not None else None}


def _pct(x, xs):
    if x is None or not xs:
        return 0.5
    return (sum(1 for y in xs if y < x) + 0.5 * sum(1 for y in xs if y == x)) / len(xs)


def add_weights(cands):
    """同平台内分位归一 → weight（0–1）与构成，写回每条候选。"""
    import math
    for plat in {c["platform"] for c in cands}:
        grp = [c for c in cands if c["platform"] == plat]
        tr = lambda k, x: None if x is None else (x if k.endswith("_rate") else math.log1p(x))
        vals = {k: [tr(k, c["pop"].get(k)) for c in grp if c["pop"].get(k) is not None] for k in POP_W}
        fr = lambda c: None if c["pop"].get("age_days") is None else FRESH_FLOOR + (1 - FRESH_FLOOR) * math.exp(-c["pop"]["age_days"] / FRESH_TAU)
        frs = sorted(x for x in (fr(c) for c in grp) if x is not None)
        fmed = frs[len(frs) // 2] if frs else (1 + FRESH_FLOOR) / 2
        for c in grp:
            parts = {k: round(_pct(tr(k, c["pop"].get(k)), vals[k]), 3) for k in POP_W}
            eng = sum(POP_W[k] * parts[k] for k in POP_W) / sum(POP_W.values())
            f = fr(c)
            c["fresh"] = round(fmed if f is None else f, 3)
            c["weight_parts"] = parts
            c["weight"] = round(eng * c["fresh"], 4)
    return cands


def pick_set(cands, n=SET_SIZE):
    """贪心分层：先保证（领域、长短、语言、平台、频道）的新覆盖，同一层里按热度权重从高到低；同频道≤2、长视频≤3。确定性。"""
    if cands and "weight" not in cands[0]:
        add_weights(cands)
    chosen, seen = [], {k: set() for k in ("domain", "bucket", "lang", "platform", "channel")}
    pool = sorted(cands, key=lambda c: c["id"])
    while pool and len(chosen) < n:
        def ok(c):
            if sum(1 for x in chosen if x["channel"] == c["channel"] and c["channel"]) >= CHANNEL_MAX:
                return False
            return not (c["bucket"] == "长" and sum(1 for x in chosen if x["bucket"] == "长") >= LONG_MAX)
        elig = [c for c in pool if ok(c)] or pool
        # 领域权重最高：同领域之间再看长短/语言/平台/频道；领域内各领域数量尽量均衡
        dom_n = {d: sum(1 for x in chosen if x["domain"] == d) for d in {c["domain"] for c in elig}}
        best = max(elig, key=lambda c: (3 * (c["domain"] not in seen["domain"]) - dom_n[c["domain"]]
                                        + sum(c[k] not in seen[k] for k in ("bucket", "lang", "platform", "channel")),
                                        c.get("weight", 0), c["id"]))
        chosen.append(best)
        pool.remove(best)
        for k in seen:
            seen[k].add(best[k])
    return chosen


def get_set(root, cache):
    """当前候选集：从可用基线里按热度+分层挑。不再永久冻结——每个挑战者开跑时拷一份进 state，整轮固定。"""
    cands = candidates(cache)
    vids = pick_set(cands)
    s = {"created": datetime.datetime.now().isoformat(timespec="seconds"), "baseline": BASELINE,
         "n_base": len(cands), "videos": vids}
    save(os.path.join(root, "set.json"), s)
    return s


# ── 模型发现 ───────────────────────────────────────────
def is_free(name, paid):
    n = name.lower()
    return name not in paid and (n.endswith(":free") or n.endswith("-free")) and not any(x in n for x in NONTEXT)


def paid_set():
    d = load(PAID_FILE, {}) if PAID_FILE else {}
    return set(d.get("models", [])) if isinstance(d, dict) else set()


def gateway_models():
    base = os.environ.get("V2O_LLM_BASE", "http://127.0.0.1:3002/v1").rstrip("/")
    key = os.environ.get("V2O_LLM_KEY", "").strip()
    if not key:
        kf = os.path.expanduser(os.environ.get("V2O_LLM_KEY_FILE", "~/.config/v2o/llm.key"))
        try:
            with open(kf) as f:
                key = f.read().strip()
        except OSError:
            key = ""
    req = urllib.request.Request(base + "/models", headers={"Authorization": f"Bearer {key}"} if key else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return [m.get("id") for m in json.load(r).get("data", []) if m.get("id")]


def bench_available():
    d = load(BENCH_FILE, {}) if BENCH_FILE else {}
    return {r.get("model"): bool(r.get("available")) for r in d.get("results", [])} if isinstance(d, dict) else {}


def discover(st, now, lister=gateway_models):
    """把网关上新的免费模型排进队列：新出现的在前，其次 vcp bench 判可用的；14 天内评过的不重评。"""
    fixed = FIXED
    try:
        names = fixed or lister()
    except Exception as e:  # 网关不在：本轮没有新候选
        st["discover_err"] = str(e)[:120]
        return
    paid, avail, ms = paid_set(), bench_available(), st.setdefault("models", {})
    known_before = set(st.get("seen_models", []))
    for n in names:
        if is_baseline(n) or not (fixed or is_free(n, paid)):
            continue
        m = ms.get(n)
        if m and m.get("status") in ("done", "unusable"):
            if now.timestamp() - m.get("done_at", 0) < RECHECK_DAYS * 86400:
                continue
            m.update(status="queued", reval=m.get("reval", 0) + 1, proto_streak=0, set=None)  # 到期重评：旧结果挪开，按当时基线重选集合
            old = os.path.join(state_root(), "runs", slug(n))
            if os.path.isdir(old):
                os.replace(old, f"{old}-{datetime.date.today():%Y%m%d}-old")
        elif not m:
            ms[n] = {"status": "queued", "found": now.isoformat(timespec="seconds"), "new": n not in known_before,
                     "avail": avail.get(n)}
    st["seen_models"] = sorted(set(st.get("seen_models", [])) | set(names))
    st["discovered"] = night_key(now)


def queue_order(st):
    ms = st.get("models", {})
    q = [n for n, m in ms.items() if m.get("status") in ("queued", "running")]
    return sorted(q, key=lambda n: (ms[n]["status"] != "running", not ms[n].get("new"), ms[n].get("avail") is False,
                                    ms[n].get("found", ""), n))


# ── 门控 ───────────────────────────────────────────────
def in_window(now, agent_inbox=None):
    if now.hour >= 23 or now.hour < 7:
        return True
    flag = os.path.join(agent_inbox, ".night_until") if agent_inbox else ""
    try:
        with open(flag) as f:
            return now < datetime.datetime.fromisoformat(f.read().strip())
    except (OSError, ValueError):
        return False


def v2o_busy():
    L = os.path.join(cache_dir(), ".lock")
    if not os.path.isdir(L):
        return False
    try:
        with open(os.path.join(L, "pid")) as f:
            os.kill(int(f.read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False  # 残留锁（进程已不在）


def inbox_pending():
    p = INBOX
    if not p or not os.path.exists(p):
        return 0
    import v2o_inbox
    return len(v2o_inbox.pending(v2o_inbox.read(p)))


def agent_busy(agent_inbox, now):
    """→ 原因字符串或 None。agent-vault：当夜队列还没喂 / 有施工卡在做或待派。未给目录时不判。"""
    if not agent_inbox or not os.path.isdir(agent_inbox):
        return None
    q = os.path.join(agent_inbox, "v2o_queue.txt")
    try:
        with open(q, encoding="utf-8") as f:
            queued = any(l.strip() for l in f)
    except OSError:
        queued = False
    fed = ""
    try:
        with open(os.path.join(agent_inbox, ".v2o_fed")) as f:
            fed = f.read().strip()
    except OSError:
        pass
    if queued and fed != night_key(now) and not os.path.exists(os.path.join(agent_inbox, ".v2o_hold")):
        return "今晚的 v2o 队列还没喂"
    doing = [f for f in os.listdir(os.path.join(agent_inbox, "doing"))] if os.path.isdir(os.path.join(agent_inbox, "doing")) else []
    if any(f.endswith(".md") for f in doing):
        return "还有施工卡在做"
    td = os.path.join(agent_inbox, "todo")
    for f in (os.listdir(td) if os.path.isdir(td) else []):
        if f.endswith(".md") and not f.startswith("_"):
            try:
                with open(os.path.join(td, f), encoding="utf-8") as fh:
                    if re.search(r"^status:\s*new\s*$", fh.read(), re.M):
                        return "还有新卡待派"
            except OSError:
                pass
    return None


def gate(now, agent_inbox=None, force=False):
    """→ None=可以跑；否则不跑的原因。"""
    if force:
        return None
    if not in_window(now, agent_inbox):
        return "不在夜窗（23:00–07:00）"
    if v2o_busy():
        return "v2o 正在跑"
    n = inbox_pending()
    if n:
        return f"v2o 收件箱还有 {n} 条待办"
    return agent_busy(agent_inbox, now)


# ── 跑一条 ─────────────────────────────────────────────
def run_one(model, cid, root, cache):
    """在隔离的工作目录、临时 vault、独立模型状态文件里，用固定模型跑一条缓存视频。→ row"""
    W = os.path.join(root, "runs", slug(model), cid)
    shutil.rmtree(W, ignore_errors=True)
    os.makedirs(W)
    for f in ("ctx.json", "transcript.md", "meta.json"):
        src = os.path.join(cache, cid, f)
        if os.path.exists(src):
            shutil.copy(src, W)
    tmpv = os.path.join(root, "tmp-vault")
    shutil.rmtree(tmpv, ignore_errors=True)
    os.makedirs(tmpv)
    env = {k: v for k, v in os.environ.items() if k not in ("V2O_LLM_MODELS", "V2O_LLM_EXTEND_ROLE", "V2O_BENCH_RESULTS")}
    env.update(V2O_LLM_MODEL=model, V2O_VAULT=tmpv, V2O_DEDUPE_DIR=tmpv, V2O_ALLOW_PAID="0", V2O_DIARY_DIGEST="0",
               V2O_LLM_MODEL_STATE=os.path.join(root, "models-scratch.json"))
    t = time.time()
    try:
        p = subprocess.run([sys.executable, os.path.join(HERE, "v2o_llm.py"), W], env=env, capture_output=True,
                           text=True, timeout=ITEM_TIMEOUT)
        rc, err = p.returncode, p.stderr.strip()[-300:]
    except subprocess.TimeoutExpired:
        rc, err = 124, f"超过 {ITEM_TIMEOUT} 秒"
    return measure(W, model, cid, rc, round(time.time() - t), err)


def newest_draft(W):
    ds = sorted(glob.glob(os.path.join(W, "drafts", "*-draft.md")), reverse=True)
    return ds[0] if ds else None


def quality(note, W):
    """一份稿子的质量指标（v2o_lint 同一套）。W 提供字幕和 ctx。"""
    issues, s = lint(note, W)
    cov = str(s.get("coverage") or "0/0").split("/")
    return dict(points=s["knowledge_points"], body_chars=s["body_chars"], ground=s["ground_n"],
                verbose=s["near_dup_pairs"] + s["boilerplate"], depth=kp_chars_median(body_of(note)) or 0,
                coverage=(int(cov[0]) / int(cov[1])) if cov[1] not in ("", "0") else 0,
                gaps=len(s.get("gaps") or []), issues=len(issues), issue_text=[i[:60] for i in issues][:6])


def baseline_row(root, cache, cid, runs=None):
    """Nemotron 日常真实运行的初稿 → 基线行（量过且源文件没变就复用；缓存被清了就用上次量的）。"""
    W, d = os.path.join(cache, cid), os.path.join(root, "baseline", cid)
    old = load(os.path.join(d, "row.json"), None)
    got = baseline_draft(W, runs) if os.path.isdir(W) else None
    if not got:
        return old
    src, run = got
    mt = os.path.getmtime(src)
    if old and old.get("src") == src and old.get("src_mtime") == mt:
        return old
    os.makedirs(d, exist_ok=True)
    shutil.copy(src, os.path.join(d, "draft.md"))
    with open(src, encoding="utf-8") as f:
        note = f.read()
    run = run or {}
    row = {"model": BASELINE, "id": cid, "rc": 0, "has_note": True, "src": src, "src_mtime": mt,
           "served": run.get("model"), "secs": run.get("llm_s"), "fin_rounds": run.get("fix_rounds"), "r429": run.get("r429") or 0,
           "at": datetime.datetime.now().isoformat(timespec="seconds"), "err": ""}
    row.update(quality(note, W))
    save(os.path.join(d, "row.json"), row)
    return row


def measure(W, model, cid, rc, secs, err=""):
    """候选这一条：量它的网关初稿（与基线同口径，不看修订和 finalize 之后的终稿）。"""
    log = load(os.path.join(W, "llm_log.json"), {"calls": [], "steps": []})
    calls = log.get("calls", [])
    row = {"model": model, "id": cid, "rc": rc, "secs": secs, "err": err,
           "at": datetime.datetime.now().isoformat(timespec="seconds"),
           "r429": sum(1 for c in calls if isinstance(c, dict) and "retry_429" in c),
           "served": next((c.get("model") for c in reversed(calls) if isinstance(c, dict) and c.get("model")), None),
           "fin_rounds": sum(1 for s in log.get("steps", []) if isinstance(s, dict) and "finalize_round" in s)}
    np_ = newest_draft(W)
    row["has_note"] = rc not in (6, 124) and bool(np_)  # 限流/超时的不算；起草成功就有初稿，后面修订失败不影响初稿
    if row["has_note"]:
        with open(np_, encoding="utf-8") as f:
            row.update(quality(f.read(), W))
    save(os.path.join(W, "row.json"), row)
    return row


def outcome_kind(rc):
    return {0: "ok", 2: "ok", 6: "busy", 124: "busy", 7: "gone", 1: "protocol", 8: "item"}.get(rc, "error")


# ── tick ───────────────────────────────────────────────
def next_job(st, sset, root, now):
    """→ (模型, 视频 id) 或 None。基线来自日常真实运行，不在这里跑；候选按队列逐个跑满自己的集合。"""
    key = night_key(now)
    if len(sset.get("videos", [])) < MIN_BASE:
        return None
    if st.get("discovered") != key:
        discover(st, now)
    for m in queue_order(st):
        info = st["models"][m]
        if info.get("skip_night") == key:
            continue
        if not info.get("set"):  # 这个挑战者第一次开跑：用当前候选集，整轮固定
            info["set"], info["set_at"] = sset["videos"], now.isoformat(timespec="seconds")
        ids = [v["id"] for v in info["set"]]
        left = [c for c in ids if not os.path.exists(os.path.join(root, "runs", slug(m), c, "row.json"))]
        if left:
            info["status"] = "running"
            return m, left[0]
        finish_model(st, m, now, "跑满一集")
    return None


def finish_model(st, m, now, why, status="done"):
    st["models"][m].update(status=status, done_at=now.timestamp(), end_reason=why)


def apply_result(st, row, now):
    """根据这一条的结果更新模型状态。→ 说明文字"""
    m, kind, key = row["model"], outcome_kind(row["rc"]), night_key(now)
    info = st.setdefault("models", {}).setdefault(m, {"status": "running"})
    if kind == "busy":  # 限流 / 额度 / 超时：本夜不再用它，结果不算（删掉 row 下次重跑）
        info["skip_night"] = key
        info["busy_n"] = info.get("busy_n", 0) + 1
        return "busy"
    if kind == "gone":
        finish_model(st, m, now, f"网关不认这个模型（{row.get('err', '')[:60]}）", "unusable")
        return "gone"
    if kind == "protocol":
        info["proto_streak"] = info.get("proto_streak", 0) + 1
        if info["proto_streak"] >= PROTO_STREAK_MAX:
            finish_model(st, m, now, f"连续 {PROTO_STREAK_MAX} 条不按协议输出，提前结束")
        return "protocol"
    info["proto_streak"] = 0
    return kind


def lock(root):
    os.makedirs(root, exist_ok=True)
    f = open(os.path.join(root, ".lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def work(root, now=None, runner=None):
    """拿锁后跑一条；→ 一行说明。"""
    now = now or datetime.datetime.now()
    lk = lock(root)
    if not lk:
        return "nightbench：上一条还在跑"
    try:
        cache = cache_dir()
        sset = get_set(root, cache)
        if len(sset.get("videos", [])) < MIN_BASE:
            return f"nightbench：等日常使用积累 Nemotron 基线（现有 {sset.get('n_base', 0)} 条，至少 {MIN_BASE} 条）"
        sp = os.path.join(root, "state.json")
        st = load(sp, {})
        job = next_job(st, sset, root, now)
        save(sp, st)
        if not job:
            report(root)
            return "nightbench：今晚没有可跑的（候选都已跑完或本夜被限流跳过）"
        m, cid = job
        row = (runner or run_one)(m, cid, root, cache)
        st = load(sp, {})
        k = apply_result(st, row, now)
        if k == "busy":  # 不留结果，下次重跑这一条
            try:
                os.remove(os.path.join(root, "runs", slug(m), cid, "row.json"))
            except OSError:
                pass
        ids = [v["id"] for v in st["models"].get(m, {}).get("set") or sset["videos"]]
        if st["models"].get(m, {}).get("status") == "running" and all(
                os.path.exists(os.path.join(root, "runs", slug(m), c, "row.json")) for c in ids):
            finish_model(st, m, now, "跑满一集")
        save(sp, st)
        if st.get("models", {}).get(m, {}).get("status") in ("done", "unusable"):
            report(root)
        return f"nightbench：{m} × {cid} → {k}（{row['secs']} 秒）"
    finally:
        lk.close()


def tick(argv):
    root = state_root()
    agent = None
    if "--agent-inbox" in argv:
        agent = argv[argv.index("--agent-inbox") + 1]
    now = datetime.datetime.now()
    why = gate(now, agent, "--now" in argv or "--force" in argv)
    if why:
        return f"nightbench：不跑（{why}）"
    n = len(candidates(cache_dir()))
    if n < MIN_BASE:
        return f"nightbench：不跑（等日常使用积累 Nemotron 基线（现有 {n} 条，至少 {MIN_BASE} 条））"
    if "--fg" in argv:
        return work(root, now)
    probe = lock(root)
    if not probe:
        return "nightbench：上一条还在跑"
    probe.close()
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "worker.log"), "a") as log:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "work"], stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
    return "nightbench：已在后台开跑一条（跑完自动退出；进度 v2o nightbench status）"


# ── 对比与报告 ─────────────────────────────────────────
def rows_of(root, m, ids):
    out = {}
    for c in ids:
        r = load(os.path.join(root, "runs", slug(m), c, "row.json"), None)
        if r:
            out[c] = r
    return out


def val(r, k):
    if k == "protocol":
        return 1 if r.get("has_note") else 0
    return r.get(k) or 0


def delta(b, c, k, sign, floor):
    """单条单维度相对基线的差，-1..1，正数=挑战者更好。"""
    if k == "protocol":
        return float(val(c, k) - val(b, k))
    if not b.get("has_note") and not c.get("has_note"):
        return None
    if not c.get("has_note"):
        return -1.0
    if not b.get("has_note"):
        return 1.0
    x, y = b.get(k), c.get(k)
    if x is None or y is None:  # 基线那边没记这一项（如日常运行的耗时、修错轮数缺失）：这一维不比
        return None
    d = sign * (y - x) / max(abs(x), floor)
    return max(-1.0, min(1.0, d))


def base_rows(root, ids, cache=None):
    cache, runs, out = cache or cache_dir(), runs_rows(), {}
    for c in ids:
        r = baseline_row(root, cache, c, runs)
        if r:
            out[c] = r
    return out


def compare(root, m, sset):
    vids = {v["id"]: v for v in sset["videos"]}
    base, ch = base_rows(root, vids), rows_of(root, m, vids)
    per = []
    for c, r in ch.items():
        if c not in base:
            continue
        ds = {k: delta(base[c], r, k, s, f) for k, _, s, f in DIMS}
        q = [v for k, v in ds.items() if k != "secs" and v is not None]
        per.append({"id": c, "domain": vids[c]["domain"], "d": ds, "score": sum(q) / len(q) if q else 0.0,
                    "b": base[c], "c": r})
    return per


def verdict(x):
    return "擅长" if x >= BETTER else ("掉链子" if x <= WORSE else "持平")


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def summarize(per):
    dims = {k: mean([p["d"][k] for p in per]) for k, *_ in DIMS}
    doms = {}
    for d in sorted({p["domain"] for p in per}):
        ps = [p for p in per if p["domain"] == d]
        dd = {k: mean([p["d"][k] for p in ps]) for k, *_ in DIMS}
        sc = mean([p["score"] for p in ps]) or 0.0
        doms[d] = {"n": len(ps), "score": round(sc, 3), "verdict": verdict(sc),
                   "strong": [n for k, n, *_ in QUALITY if (dd[k] or 0) >= BETTER],
                   "weak": [n for k, n, *_ in QUALITY if (dd[k] or 0) <= WORSE],
                   "worst": max(ps, key=lambda p: abs(p["score"]))["id"]}
    return {"score": round(mean([p["score"] for p in per]) or 0.0, 3),
            "dims": {k: (round(v, 3) if v is not None else None) for k, v in dims.items()}, "domains": doms}


def first_kp(path, limit=300):
    try:
        with open(path or "", encoding="utf-8") as f:
            body = body_of(f.read())
    except OSError:
        return "（没有稿子）"
    blocks = kp_blocks(body)
    txt = "\n".join(blocks[0]) if blocks else body
    txt = re.sub(r"\n{2,}", "\n", txt).strip()
    return txt[:limit] + ("…" if len(txt) > limit else "")


def report(root):
    sset = load(os.path.join(root, "set.json"), {})
    st = load(os.path.join(root, "state.json"), {})
    if not sset.get("videos"):
        return None
    vids = {v["id"]: v for v in sset["videos"]}
    for info in st.get("models", {}).values():  # 各挑战者自己的集合里可能有当前候选集外的视频
        for v in info.get("set") or []:
            vids.setdefault(v["id"], v)
    latest = {"baseline": BASELINE, "updated": datetime.datetime.now().isoformat(timespec="seconds"),
              "thresholds": {"better": BETTER, "worse": WORSE}, "models": {}}
    L = ["---", 'title: "v2o 模型效能报告"', "type: v2o-report", f"updated: {datetime.date.today()}", "---",
         "# v2o 模型效能报告（夜跑自动生成）", "",
         f"- 基线：`{BASELINE}` 在日常真实处理视频时留下的网关初稿（不单独跑；修订、finalize、Claude 修稿之前的那版）。"
         f"当前可用基线 {sset.get('n_base', len(sset['videos']))} 条。候选模型在同样视频上跑一遍，同样取网关初稿比。",
         "- 每个挑战者开跑时从当时的可用基线里选定自己的对比集合，整轮固定；各模型的集合见各自详情。",
         f"- 判定：每个维度算「相对基线的差」（-1～1，正数=比基线好；按基线值归一，分母有下限防止小数放大）。"
         f"领域内平均 ≥ +{BETTER} 记**擅长**，≤ {WORSE} 记**掉链子**，其余持平。综合分不含速度，速度单列。",
         "- 维度：" + "、".join(n for _, n, *_ in DIMS) + "。没出稿的一条，所有质量维度记 -1。", "",
         "## 当前候选集", "", "选题：先保证领域/长短/语言/平台覆盖，同一层里按热度权重高的优先。权重 = 同平台分位加权"
         f"（{'、'.join(f'{k} {w}' for k, w in POP_W.items())}，log1p 后取分位，缺失记 0.5）× 新鲜度"
         f"（{FRESH_FLOOR}+{1 - FRESH_FLOOR:.1f}·e^(-天数/{FRESH_TAU})）。", "",
         "| 视频 | 领域 | 时长 | 平台 | 权重 | 标题 |", "|---|---|---|---|---|---|"]
    L += [f"| {v['id']} | {v['domain']} | {v['minutes']:.0f} 分 | {v['platform']} | {v.get('weight', '–')} | {str(v['title'])[:40]} |"
          for v in sset["videos"]]
    sections, table = [], []
    for m, info in sorted(st.get("models", {}).items()):
        mset = {"videos": info.get("set") or []}
        per = compare(root, m, mset)
        rows = rows_of(root, m, {v["id"]: v for v in mset["videos"]})
        avail = {"busy_nights": info.get("busy_n", 0), "r429": sum(r.get("r429", 0) for r in rows.values()),
                 "timeouts": sum(1 for r in rows.values() if r.get("rc") == 124),
                 "protocol_fail": sum(1 for r in rows.values() if r.get("rc") == 1)}
        if not per:
            table.append(f"| `{m}` | {info.get('status')} | – | " + " | ".join("–" for _ in DIMS) + f" | – | – | {info.get('end_reason', '')} |")
            latest["models"][m] = {"status": info.get("status"), "videos": 0, "availability": avail,
                                   "note": info.get("end_reason", "")}
            continue
        s = summarize(per)
        good = [d for d, x in s["domains"].items() if x["verdict"] == "擅长"]
        bad = [d for d, x in s["domains"].items() if x["verdict"] == "掉链子"]
        fmt = lambda x: "–" if x is None else f"{x:+.2f}"
        table.append(f"| `{m}` | {info.get('status')} {len(per)}/{len(vids)} | **{s['score']:+.2f}** | "
                     + " | ".join(fmt(s["dims"][k]) for k, *_ in DIMS)
                     + f" | {'、'.join(good) or '–'} | {'、'.join(bad) or '–'} | 429×{avail['r429']} 超时×{avail['timeouts']} |")
        latest["models"][m] = {"status": info.get("status"), "videos": len(per), "score": s["score"], "dims": s["dims"],
                               "domains": {d: {k: x[k] for k in ("n", "score", "verdict", "strong", "weak")}
                                           for d, x in s["domains"].items()},
                               "availability": avail, "evaluated": info.get("done_at")}
        sec = [f"### `{m}`", "",
               f"**对比集合**（{len(mset['videos'])} 条，选定于 {info.get('set_at', '–')}）："
               + "、".join(v["id"] for v in mset["videos"]), "",
               f"**总体**：相对基线 {s['score']:+.2f}（{verdict(s['score'])}）；"
               f"擅长领域：{'、'.join(good) or '无'}；掉链子领域：{'、'.join(bad) or '无'}。"
               + (f" 结束原因：{info['end_reason']}。" if info.get("end_reason") else ""), "",
               "| 领域 | 视频数 | 结论 | 强项 | 短板 |", "|---|---|---|---|---|"]
        sec += [f"| {d} | {x['n']} | {x['verdict']}（{x['score']:+.2f}） | {'、'.join(x['strong']) or '–'} | {'、'.join(x['weak']) or '–'} |"
                for d, x in s["domains"].items()]
        iss = {}
        for r in rows.values():
            for t in r.get("issue_text", []):
                k = re.split(r"[：:，,（(]", t)[0][:24]
                iss[k] = iss.get(k, 0) + 1
        top = sorted(iss.items(), key=lambda x: -x[1])[:5]
        sec += ["", "**典型问题**（finalize 后仍残留，按出现次数）：" + ("；".join(f"{k}×{n}" for k, n in top) or "无"),
                f"**可用性**：本夜被限流跳过 {avail['busy_nights']} 次；429 重试 {avail['r429']} 次；超时 {avail['timeouts']} 条；"
                f"不按协议 {avail['protocol_fail']} 条。", ""]
        for d, x in s["domains"].items():
            c = x["worst"]
            sec += [f"**{d} · 差距最大的一条**（{c}，{vids[c]['title'][:30]}）", "",
                    "> [!quote]- 基线（Nemotron 日常初稿）", *("> " + l for l in first_kp(os.path.join(root, "baseline", c, "draft.md")).splitlines()), "",
                    f"> [!quote]- {m}", *("> " + l for l in first_kp(newest_draft(os.path.join(root, "runs", slug(m), c))).splitlines()), ""]
        sections += sec
    L += ["", "## 总表", "", "| 模型 | 状态 | 综合 | " + " | ".join(n for _, n, *_ in DIMS) + " | 擅长 | 掉链子 | 可用性 |",
          "|" + "---|" * (len(DIMS) + 6)] + (table or ["| （还没有候选模型跑完） |" + " |" * (len(DIMS) + 5)])
    L += ["", "## 各模型详情", ""] + sections
    save(os.path.join(root, "latest.json"), latest)
    vault = os.environ.get("V2O_VAULT", "")
    out = os.path.join(vault, "_v2o", "模型效能报告.md") if vault and os.path.isdir(vault) else os.path.join(root, "模型效能报告.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    os.replace(out + ".tmp", out)
    return out


def status(root):
    st = load(os.path.join(root, "state.json"), {})
    n = len(candidates(cache_dir()))
    out = [f"基线 {BASELINE}：取日常真实运行的网关初稿，可用 {n} 条"
           + (f"（等日常使用积累 Nemotron 基线（现有 {n} 条），至少 {MIN_BASE} 条才开跑）" if n < MIN_BASE else "")]
    for m in queue_order(st) + [k for k, i in st.get("models", {}).items() if i.get("status") in ("done", "unusable")]:
        i = st["models"][m]
        ids = [v["id"] for v in i.get("set") or []]
        out.append(f"  {m}：{i.get('status')} {len(rows_of(root, m, ids))}/{len(ids) or '–'} {i.get('end_reason', '')}")
    return "\n".join(out)


def main(argv):
    cmd = argv[0] if argv else "status"
    root = state_root()
    if cmd == "tick":
        print(tick(argv[1:]))
    elif cmd == "work":
        print(work(root))
    elif cmd == "status":
        print(status(root))
    elif cmd == "report":
        print(report(root) or "还没有视频集")
    elif cmd == "set":
        s = get_set(root, cache_dir())
        for v in s.get("videos", []):
            print(f"{v['id']}\t{v['domain']}\t{v['minutes']:.0f}分\t权重 {v.get('weight', '–')}\t{v['title'][:40]}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))  # exit: 0,2
