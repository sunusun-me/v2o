#!/usr/bin/env python3
"""固定 canary 视频回归（第四轮评审 #4）：用缓存字幕重跑 hy4，和这几条视频自己的历史结果比。
发现「同一个模型 ID 被悄悄换了实现」最直接的办法：视频不变、提示词不变，只有模型会变。

用法:
  v2o_canary.py run [--runs N]     跑 N 轮（默认 2，V2O_CANARY_RUNS）后输出报告；只调 hy4，写临时 vault，不碰真实 vault
  v2o_canary.py report             只看报告
  v2o_canary.py rebase [原因]      有意改了模型 / 提示词 / 质检规则后重设基线
  v2o_canary.py seed <bench目录>…  把已有的 v2o_bench.py 输出导入历史（建立基线用）
视频: V2O_CANARY_IDS（空格分隔的缓存目录名），默认一条讲座、一条访谈、一条叙事类。
历史: $V2O_CACHE/canary.jsonl，每行一次（视频 × 运行）的结果，带模型名、提示词和质检规则的哈希。
判定: 见 report()：冻结基线（rebase 之后每条最早 10 次成功）+ 最新一批的对数比值均值，单侧下降超过 1.96·SE 才告警。
      2026-11-29 实测基线对数标准差：知识点 0.13–0.15、字数 0.09–0.11；3 条 × 2 次时模拟误报约 5%、检出 25% 下降约 99%。
      退出码非 0、网关返回的模型名与基线多数不同，逐条告警。提示词或质检规则哈希与基线不同会注明（那是我们自己改的）。
"""
import collections, glob, hashlib, json, math, os, statistics, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))
HIST = f"{CACHE}/canary.jsonl"
IDS = (os.environ.get("V2O_CANARY_IDS") or "youtube-R4KL-xeNYZE youtube-XDCnpgTcQMo bilibili-BV1Toxx6nEAd").split()
MIN_HIST = 5      # 每条视频基线至少几次成功才判定
BASE_N = 10       # 基线取 rebase 之后每条视频最早的几次成功，之后冻结
Z = 1.96          # 单侧；知识点、字数两项各约 2.5%，合计误报约 5%
SIGMA_FLOOR = 0.08
RUNS = int(os.environ.get("V2O_CANARY_RUNS", "2"))  # 每次 v2o canary 默认跑几轮（3 条 × 2 = 6 次）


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
    os.makedirs(CACHE, exist_ok=True)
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


def report(hist):
    """冻结基线 + 对数比值单侧判定（第五轮评审 #1）。

    基线：最近一次 rebase 标记之后，每条视频最早的 BASE_N 次成功记录，之后不再变（模型退化后坏记录不会混进来）。
    判定：最新一批（同一次 v2o canary 的所有轮）里每次成功运行算 log(值 / 本视频基线中位数)，取平均 m；
          σ 取基线里各视频对数值的合并标准差（下限 SIGMA_FLOOR），
          SE = σ·sqrt(1/n + π/(2·nb·nv))（n 本批次数、nb 每条基线次数、nv 视频数），m < −Z·SE 才告警，只看下降。
    """
    if not hist:
        return "还没有 canary 记录：运行 v2o canary（或 v2o_canary.py seed <bench 目录> 导入旧结果）。"
    k0 = max((i for i, r in enumerate(hist) if r.get("rebase")), default=-1)
    seg = [r for r in hist[k0 + 1:] if r.get("id") in IDS]
    out, alarms, notes = [], [], []
    base, used = {}, set()
    for vid in IDS:
        ok = [r for r in seg if r["id"] == vid and r.get("rc") == 0 and r.get("kp") and r.get("chars")][:BASE_N]
        base[vid] = ok
        used.update(id(r) for r in ok)
    if not seg:
        return f"canary：基线已在 {hist[k0]['rebase'][:16]} 重设，还没有新记录；运行 v2o canary 建基线（每条需 {MIN_HIST} 次）"
    last_b = batch_of(seg[-1])
    cur = [r for r in seg if batch_of(r) == last_b and id(r) not in used]
    short = [v for v in IDS if len(base[v]) < MIN_HIST]
    head_base = "，".join(f"{v} {len(base[v])}" for v in IDS)
    for r in cur:
        if r.get("rc") != 0:
            alarms.append(f"{r['id']} 退出码 {r.get('rc')}")
    if short:
        out.append(f"基线还在建（每条需 {MIN_HIST} 次成功，现在：{head_base}）；这一批计入基线，不做判定")
    elif not cur:
        out.append(f"最新一批的记录都在基线里（基线：{head_base}），没有可判定的新运行")
    else:
        good = [r for r in cur if r.get("rc") == 0 and r.get("kp") and r.get("chars")]
        nb = sum(len(base[v]) for v in IDS) / len(IDS)
        for k, lab in (("kp", "知识点"), ("chars", "字数")):
            meds = {v: math.log(statistics.median(r[k] for r in base[v])) for v in IDS}
            resid = [math.log(r[k]) - meds[r["id"]] for v in IDS for r in base[v]]
            sigma = max(SIGMA_FLOOR, math.sqrt(sum(x * x for x in resid) / max(1, len(resid) - len(IDS))))
            if not good:
                continue
            m = sum(math.log(r[k]) - meds[r["id"]] for r in good) / len(good)
            se = sigma * math.sqrt(1 / len(good) + math.pi / (2 * nb * len(IDS)))
            thr = -Z * se
            out.append(f"{lab}：本批 {len(good)} 次，为基线中位数的 {math.exp(m):.0%}（告警线 {math.exp(thr):.0%}，σ={sigma:.2f}）")
            if m < thr:
                alarms.append(f"{lab}降到基线的 {math.exp(m):.0%}（告警线 {math.exp(thr):.0%}）")
        bg = [r.get("ground") or 0 for v in IDS for r in base[v]]
        cg = [r.get("ground") or 0 for r in good]
        if cg:
            out.append(f"事实问题：本批平均 {sum(cg) / len(cg):.1f}，基线平均 {sum(bg) / len(bg):.1f}（只展示，不判定）")
    bm = collections.Counter(r.get("model") for v in IDS for r in base[v] if r.get("model"))
    for r in cur:
        if bm and r.get("model") and r["model"] != bm.most_common(1)[0][0]:
            alarms.append(f"{r['id']} 模型名变了：{bm.most_common(1)[0][0]} → {r['model']}（确认后可 v2o canary rebase）")
            break
    for k, lab in (("prompt_sha", "提示词"), ("lint_sha", "质检规则")):
        bh = [r.get(k) for v in IDS for r in base[v] if r.get(k)]
        ch = [r.get(k) for r in cur if r.get(k)]
        if bh and ch and ch[-1] != bh[-1]:
            notes.append(lab)
    if notes:
        out.append("（" + "、".join(notes) + "在基线之后改过：偏移可能是我们自己的改动；确认无误后运行 v2o canary rebase 重设基线）")
    head = (f"canary {len(IDS)} 条视频，最新一批 {len(cur)} 次，基线每条 {head_base} 次；"
            + ("⚠️ " + "；".join(alarms) if alarms else "无告警"))
    return "\n".join([head] + out)


def main():
    a = sys.argv[1:] or ["report"]
    if a[0] == "run":
        sys.path.insert(0, HERE)
        import v2o_gateway as gateway
        if not gateway.alive():  # 先查网关：不在就别跑 bench，也不写历史
            print(f"网关不可用（{gateway.root()} 连不上），canary 没有运行；{gateway.START_HINT}后重跑", file=sys.stderr)
            sys.exit(6)
        n = int(a[a.index("--runs") + 1]) if "--runs" in a else RUNS
        batch = time.strftime("%Y%m%d-%H%M%S")
        for i in range(n):
            out = f"{CACHE}/canary/{time.strftime('%Y%m%d-%H%M%S')}"
            p = subprocess.run(["python3", f"{HERE}/v2o_bench.py", out, *IDS, "-j", str(len(IDS))])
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
        append([{"rebase": time.strftime("%Y-%m-%dT%H:%M:%S"), "why": " ".join(a[1:])}])
        print(f"已重设基线：之后每条视频的前 {BASE_N} 次成功运行作为新基线（至少 {MIN_HIST} 次才开始判定）")
    elif a[0] == "report":
        print(report(load()))
    else:
        print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main()
