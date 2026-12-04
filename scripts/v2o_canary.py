#!/usr/bin/env python3
"""固定 canary 视频回归（第四轮评审 #4）：用缓存字幕重跑 hy4，和这几条视频自己的历史结果比。
发现「同一个模型 ID 被悄悄换了实现」最直接的办法：视频不变、提示词不变，只有模型会变。

用法:
  v2o_canary.py run [--runs N]     跑 N 轮（默认 2，V2O_CANARY_RUNS）后输出报告；只调 hy4，写临时 vault，不碰真实 vault
  v2o_canary.py report             只看报告
  v2o_canary.py rebase [--run] [原因]  有意改了模型 / 提示词 / 质检规则后重设基线；--run 立刻跑满新基线（8 轮）
  v2o_canary.py seed <bench目录>…  把已有的 v2o_bench.py 输出导入历史（建立基线用）
视频: V2O_CANARY_IDS（空格分隔的缓存目录名），默认一条讲座、一条访谈、一条叙事类。
模型: 固定一个，不跟模型链降级走：V2O_CANARY_MODEL > V2O_LLM_MODEL > V2O_LLM_MODELS 链头（见 pinned_model）。
历史: $V2O_STATE/canary.jsonl（默认 ~/.local/share/v2o；rebase 标记也在里面，即基线），每行一次（视频 × 运行）的结果，带模型名、提示词和质检规则的哈希。
判定: 见 report()：冻结基线（rebase 之后每条最早 10 次成功）+ 最新一批的对数比值均值，单侧下降超过 1.96·SE 才告警。
      2026-11-29 实测基线对数标准差：知识点 0.13–0.15、字数 0.09–0.11；3 条 × 2 次时模拟误报约 5%、检出 25% 下降约 99%。
      退出码非 0、网关返回的模型名与基线多数不同，逐条告警。提示词或质检规则哈希与基线不同会注明（那是我们自己改的）。
"""
import collections, glob, hashlib, json, math, os, statistics, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import v2o_runs as runs  # noqa: E402

CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))  # bench 原始输出（可丢）
STATE = runs.state_dir()
HIST = f"{STATE}/canary.jsonl"
IDS = (os.environ.get("V2O_CANARY_IDS") or "youtube-R4KL-xeNYZE youtube-XDCnpgTcQMo bilibili-BV1Toxx6nEAd").split()
MIN_HIST = 8      # 每条视频基线至少几次成功才判定（第六轮 #2：5 次时 σ 估计误差约 20%）
BASE_N = 10       # 基线取 rebase 之后每条视频最早的几次成功，之后冻结
Z = 1.645         # 单侧 5%，只用于主指标「知识点」；按基线自由度换成 t 分位数（第六轮 #2）
SIGMA_FLOOR = 0.08
SIGMA_WARN = 0.25  # σ 超过它时 3×2 的功效明显下降，提示加跑
BLIND_FLOOR = 0.60  # 建新基线期间，相对旧基线降到这以下才告警（只抓大幅退化）
REBASE_DROP = 0.75  # 新基线建好后，若比旧基线低到这以下，提醒确认是不是预期的变化
RUNS = int(os.environ.get("V2O_CANARY_RUNS", "2"))  # 每次 v2o canary 默认跑几轮（3 条 × 2 = 6 次）


def pinned_model(env=None):
    """canary 固定跑哪个模型（2026-12-03）：V2O_CANARY_MODEL > V2O_LLM_MODEL > V2O_LLM_MODELS 链头；都没有 → None（沿用 v2o_llm 默认）。
    canary 要抓的是「同一个模型被悄悄换了」；跟着模型链走，链降级（冷却 / vcp bench 判不可用）会被误报成模型退化。"""
    env = os.environ if env is None else env
    for k in ("V2O_CANARY_MODEL", "V2O_LLM_MODEL"):
        if (v := (env.get(k) or "").strip()):
            return v
    chain = [x.strip() for x in (env.get("V2O_LLM_MODELS") or "").split(",") if x.strip()]
    return chain[0] if chain else None


def sha(path):
    try:
        return hashlib.sha1(open(path, "rb").read()).hexdigest()[:10]
    except OSError:
        return None


def rows_from_bench(out, source, batch=None):
    """读一个 v2o_bench.py 输出目录，返回历史记录行。"""
    try:
        b = json.load(open(f"{out}/bench.json", encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(f"{out}/bench.json")))
    res = []
    for r in b.get("rows", []):
        model = None
        try:
            calls = json.load(open(f"{out}/{r['id']}/llm_log.json", encoding="utf-8")).get("calls", [])
            model = next((c.get("model") for c in reversed(calls) if c.get("model")), None)
        except (OSError, ValueError):
            pass
        res.append({"ts": ts, "id": r["id"], "rc": r.get("rc"), "kp": r.get("points"), "chars": r.get("body_chars"),
                    "ground": r.get("ground"), "coverage": r.get("coverage"), "secs": r.get("secs"), "model": model,
                    "lint_sha": (b.get("lint") or {}).get("sha1"), "prompt_sha": None if source == "seed" else
                    sha(f"{SKILL}/references/prompt-llm.md"), "source": source, "dir": out, "batch": batch or out})
    return res


def append(rows):
    os.makedirs(os.path.dirname(HIST), exist_ok=True)
    with open(HIST, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def load():
    if not os.path.exists(HIST):
        return []
    with open(HIST, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def batch_of(r):
    return r.get("batch") or r.get("dir") or r.get("ts")


def t_quantile(z, df):
    """标准正态分位数 z → 自由度 df 的 t 分位数（Cornish-Fisher 近似，df≥5 时误差 <1%）。"""
    if df <= 0:
        return z
    return z + (z ** 3 + z) / (4 * df) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * df ** 2)


def baseline(seg):
    """每条视频最早 BASE_N 次成功（冻结）。"""
    return {v: [r for r in seg if r["id"] == v and r.get("rc") == 0 and r.get("kp") and r.get("chars")][:BASE_N]
            for v in IDS}


def full(base):
    return all(len(base[v]) >= MIN_HIST for v in IDS)


def geo_ratio(rows, base, k):
    """rows 相对 base 各视频中位数的对数比值均值 → 比值。"""
    xs = [math.log(r[k]) - math.log(statistics.median(x[k] for x in base[r["id"]])) for r in rows if base.get(r["id"])]
    return math.exp(sum(xs) / len(xs)) if xs else None


def report(hist):
    """冻结基线 + 对数比值单侧判定（第五轮 #1，第六轮 #2 #3 调整）。

    基线：最近一次 rebase 之后，每条视频最早的 BASE_N 次成功，之后不再变；每条满 MIN_HIST 次才判定。
    判定：最新一批（同一次 v2o canary 的所有轮）每次成功运行算 log(值 / 本视频基线中位数)，取平均 m；
          σ 取基线各视频对数值的合并标准差（下限 SIGMA_FLOOR），自由度 df = 基线次数 − 视频数；
          SE = σ·sqrt(1/n + π/(2·nb·nv))；主指标「知识点」m < −t(df)·SE 告警（单侧 5%）；字数只展示。
    建基线期间：若有旧基线（上一次 rebase 之前那段），本批相对旧基线降到 BLIND_FLOOR 以下就告警。
    新基线建好后：打印新基线 / 旧基线；低于 REBASE_DROP 提醒确认（防止一键 rebase 接受了退化的模型）。
    """
    if not hist:
        return "还没有 canary 记录：运行 v2o canary（或 v2o_canary.py seed <bench 目录> 导入旧结果）。"
    marks = [i for i, r in enumerate(hist) if r.get("rebase")]
    k0 = marks[-1] if marks else -1
    seg = [r for r in hist[k0 + 1:] if r.get("id") in IDS]
    old = None  # 往前找最近一段满了的基线（连续 rebase 时跳过中间没建满的段）
    bounds = [-1] + marks
    for a, b in zip(reversed(bounds[:-1]), reversed(bounds[1:])):
        cand = baseline([r for r in hist[a + 1:b] if r.get("id") in IDS])
        if full(cand):
            old = cand
            break
    out, alarms, notes = [], [], []
    base = baseline(seg)
    used = {id(r) for v in IDS for r in base[v]}
    if not seg:
        return (f"canary：基线已在 {hist[k0]['rebase'][:16]} 重设，还没有新记录；"
                f"运行 v2o canary --runs {MIN_HIST} 建基线（每条需 {MIN_HIST} 次）")
    last_b = batch_of(seg[-1])
    batch_rows = [r for r in seg if batch_of(r) == last_b]
    cur = [r for r in batch_rows if id(r) not in used]
    head_base = "，".join(f"{v} {len(base[v])}" for v in IDS)
    for r in batch_rows:
        if r.get("rc") != 0:
            alarms.append(f"{r['id']} 退出码 {r.get('rc')}")
    if not full(base):
        out.append(f"基线还在建（每条需 {MIN_HIST} 次成功，现在：{head_base}）；这一批计入基线，不做常规判定")
        good_b = [r for r in batch_rows if r.get("rc") == 0 and r.get("kp")]
        if old and good_b:
            g = geo_ratio(good_b, old, "kp")
            out.append(f"盲区宽松判定：本批知识点为旧基线的 {g:.0%}（低于 {BLIND_FLOOR:.0%} 才告警）")
            if g < BLIND_FLOOR:
                alarms.append(f"建基线期间知识点降到旧基线的 {g:.0%}（大幅退化）")
    elif not cur:
        out.append(f"最新一批的记录都在基线里（基线：{head_base}），没有可判定的新运行")
    else:
        good = [r for r in cur if r.get("rc") == 0 and r.get("kp") and r.get("chars")]
        nb = sum(len(base[v]) for v in IDS) / len(IDS)
        for k, lab, primary in (("kp", "知识点", True), ("chars", "字数", False)):
            meds = {v: math.log(statistics.median(r[k] for r in base[v])) for v in IDS}
            resid = [math.log(r[k]) - meds[r["id"]] for v in IDS for r in base[v]]
            df = max(1, len(resid) - len(IDS))
            sigma = max(SIGMA_FLOOR, math.sqrt(sum(x * x for x in resid) / df))
            if not good:
                continue
            m = sum(math.log(r[k]) - meds[r["id"]] for r in good) / len(good)
            se = sigma * math.sqrt(1 / len(good) + math.pi / (2 * nb * len(IDS)))
            thr = -t_quantile(Z, df) * se
            if primary:
                out.append(f"{lab}（主指标）：本批 {len(good)} 次，为基线中位数的 {math.exp(m):.0%}"
                           f"（告警线 {math.exp(thr):.0%}，σ={sigma:.2f}，df={df}）")
                if m < thr:
                    alarms.append(f"{lab}降到基线的 {math.exp(m):.0%}（告警线 {math.exp(thr):.0%}）")
                if sigma > SIGMA_WARN:
                    out.append(f"  σ={sigma:.2f} 偏大，本批功效不足：建议 v2o canary --runs 4 加跑")
            else:
                out.append(f"{lab}：本批为基线中位数的 {math.exp(m):.0%}（σ={sigma:.2f}，只展示）")
        bg = [r.get("ground") or 0 for v in IDS for r in base[v]]
        cg = [r.get("ground") or 0 for r in good]
        if cg:
            out.append(f"事实问题：本批平均 {sum(cg) / len(cg):.1f}，基线平均 {sum(bg) / len(bg):.1f}（只展示，不判定）")
    if old and full(base):
        rows = [r for v in IDS for r in base[v]]
        g = geo_ratio(rows, old, "kp")
        out.append(f"新基线 / 旧基线：知识点 {g:.0%}，字数 {geo_ratio(rows, old, 'chars'):.0%}")
        if g < REBASE_DROP:
            alarms.append(f"新基线知识点只有旧基线的 {g:.0%}：确认这是预期的变化，而不是 rebase 时接受了退化的模型")
    bm = collections.Counter(r.get("model") for v in IDS for r in base[v] if r.get("model"))
    for r in cur:
        if bm and r.get("model") and r["model"] != bm.most_common(1)[0][0]:
            alarms.append(f"{r['id']} 模型名变了：{bm.most_common(1)[0][0]} → {r['model']}（先确认是不是预期的替换，再 rebase）")
            break
    for k, lab in (("prompt_sha", "提示词"), ("lint_sha", "质检规则")):
        bh = [r.get(k) for v in IDS for r in base[v] if r.get(k)]
        ch = [r.get(k) for r in cur if r.get(k)]
        if bh and ch and ch[-1] != bh[-1]:
            notes.append(lab)
    if notes:
        out.append("（" + "、".join(notes) + "在基线之后改过：偏移可能是我们自己的改动。确认是自己的改动后再 "
                   "v2o canary rebase --run；rebase 之后报告会给出新旧基线对比）")
    head = (f"canary {len(IDS)} 条视频，最新一批 {len(batch_rows)} 次，基线每条 {head_base} 次；"
            + ("⚠️ " + "；".join(alarms) if alarms else "无告警"))
    return "\n".join([head] + out)


def main():
    a = sys.argv[1:] or ["report"]
    runs.migrate(CACHE, STATE)
    if a[0] == "run":
        sys.path.insert(0, HERE)
        import v2o_gateway as gateway
        if (w := gateway.why_down()):  # 先查网关：不在就别跑 bench，也不写历史
            print(f"网关不可用（{w}），canary 没有运行；{gateway.START_HINT}后重跑", file=sys.stderr)
            sys.exit(6)
        n = int(a[a.index("--runs") + 1]) if "--runs" in a else RUNS
        batch = time.strftime("%Y%m%d-%H%M%S")
        env = dict(os.environ)
        if (pm := pinned_model()):
            env["V2O_LLM_MODEL"] = pm
            print(f"canary 固定模型：{pm}（V2O_CANARY_MODEL 可改）", file=sys.stderr)
        for i in range(n):
            out = f"{CACHE}/canary/{time.strftime('%Y%m%d-%H%M%S')}"
            p = subprocess.run(["python3", f"{HERE}/v2o_bench.py", out, *IDS, "-j", str(len(IDS))], env=env)
            rows = rows_from_bench(out, "live", batch)
            if not rows:
                print(f"第 {i + 1} 轮没有产出 bench.json（v2o_bench 退出码 {p.returncode}），停止", file=sys.stderr)
                sys.exit(1)
            if all(r["rc"] in (6, 7) for r in rows):  # 网关没起或配置错：不是模型的问题，不写进历史
                print("网关不可用或配置错误（退出码 6/7），这一轮不计入历史；启动网关后重跑", file=sys.stderr)
                sys.exit(1)
            append(rows)
        print(report(load()))
    elif a[0] == "seed":
        rows = [r for d in a[1:] for r in rows_from_bench(d, "seed") if r["id"] in IDS]
        append(rows)
        print(f"导入 {len(rows)} 条")
    elif a[0] == "rebase":  # 有意换了模型 / 提示词 / 质检规则之后：之后的前 BASE_N 次重新做基线
        go = "--run" in a
        why = " ".join(x for x in a[1:] if x != "--run")
        append([{"rebase": time.strftime("%Y-%m-%dT%H:%M:%S"), "why": why}])
        print(f"已重设基线：之后每条视频的前 {BASE_N} 次成功运行作为新基线（至少 {MIN_HIST} 次才开始判定）")
        if go:  # 第六轮 #3：rebase 后立刻把基线跑满，盲区从几天缩到十几分钟
            os.execv(sys.executable, [sys.executable, __file__, "run", "--runs", str(MIN_HIST)])
    elif a[0] == "report":
        print(report(load()))
    else:
        print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main()
