#!/usr/bin/env python3
"""固定 canary 视频回归（第四轮评审 #4）：用缓存字幕重跑 hy4，和这几条视频自己的历史结果比。
发现「同一个模型 ID 被悄悄换了实现」最直接的办法：视频不变、提示词不变，只有模型会变。

用法:
  v2o_canary.py run [--runs N]     跑 N 轮（默认 1）后输出报告；只调 hy4，写临时 vault，不碰真实 vault
  v2o_canary.py report             只看报告
  v2o_canary.py seed <bench目录>…  把已有的 v2o_bench.py 输出导入历史（建立基线用）
视频: V2O_CANARY_IDS（空格分隔的缓存目录名），默认一条讲座、一条访谈、一条叙事类。
历史: $V2O_CACHE/canary.jsonl，每行一次（视频 × 运行）的结果，带模型名、提示词和质检规则的哈希。
判定: hy4 单次波动很大（同一视频 28 次知识点 12–30），所以不按单条判：每条视频算「最新 / 自己历史中位数」
      （历史 ≥5 次才算），几条视频的平均比值落在 70%–140% 之外才告警。退出码非 0、网关返回的模型名
      与历史多数不同，逐条告警。提示词或质检规则哈希变了会注明（那是我们自己改的）。
"""
import collections, glob, hashlib, json, os, statistics, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))
HIST = f"{CACHE}/canary.jsonl"
IDS = (os.environ.get("V2O_CANARY_IDS") or "youtube-R4KL-xeNYZE youtube-XDCnpgTcQMo bilibili-BV1Toxx6nEAd").split()
MIN_HIST = 5
BAND = (0.7, 1.4)  # 几条视频平均比值的正常范围


def sha(path):
    try:
        return hashlib.sha1(open(path, "rb").read()).hexdigest()[:10]
    except OSError:
        return None


def rows_from_bench(out, source):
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
                    sha(f"{SKILL}/references/prompt-llm.md"), "source": source, "dir": out})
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


def report(hist):
    if not hist:
        return "还没有 canary 记录：运行 v2o canary（或 v2o_canary.py seed <bench 目录> 导入旧结果）。"
    out, alarms, ratios = [], [], {"kp": [], "chars": []}
    by = collections.defaultdict(list)
    for r in hist:
        by[r["id"]].append(r)
    for vid in IDS:
        rs = by.get(vid)
        if not rs:
            out.append(f"{vid}: 还没有记录")
            continue
        last, prev = rs[-1], [r for r in rs[:-1] if r.get("rc") == 0]
        line = (f"{vid}: 最新 {last['ts'][:16]} rc={last['rc']} 知识点 {last['kp']} 字数 {last['chars']} "
                f"事实问题 {last['ground']} 覆盖 {last['coverage']} {last['secs']}s")
        if last["rc"] != 0:
            alarms.append(f"{vid} 退出码 {last['rc']}")
        if len(prev) < MIN_HIST:
            line += f"  （历史 {len(prev)} 次，满 {MIN_HIST} 次后计入判定）"
        elif last["rc"] == 0:
            parts = []
            for k, lab in (("kp", "知识点"), ("chars", "字数")):
                med = statistics.median(r[k] for r in prev if r.get(k))
                ratios[k].append(last[k] / med)
                parts.append(f"{lab}为历史中位数的 {last[k] / med:.0%}")
            line += "  （" + "，".join(parts) + "）"
            models = collections.Counter(r.get("model") for r in prev if r.get("model"))
            if models and last.get("model") and last["model"] != models.most_common(1)[0][0]:
                alarms.append(f"{vid} 模型名变了：{models.most_common(1)[0][0]} → {last['model']}")
        out.append(line)
    # 单条单次波动很大（同一视频 28 次知识点 12–30），只看几条视频的平均比值：模型被换会让它们一起偏
    for k, lab in (("kp", "知识点"), ("chars", "字数")):
        if len(ratios[k]) >= 2:
            m = sum(ratios[k]) / len(ratios[k])
            out.append(f"{lab}：{len(ratios[k])} 条视频平均为各自历史中位数的 {m:.0%}")
            if not BAND[0] <= m <= BAND[1]:
                alarms.append(f"{lab}整体偏到 {m:.0%}（正常 {BAND[0]:.0%}–{BAND[1]:.0%}）")
    last_all = [by[v][-1] for v in IDS if by.get(v)]
    prev_all = [by[v][-2] for v in IDS if len(by.get(v, [])) > 1]
    changed = [lab for k, lab in (("prompt_sha", "提示词"), ("lint_sha", "质检规则"))
               if any(a.get(k) and b.get(k) and a[k] != b[k] for a, b in zip(last_all, prev_all))]
    if alarms and changed:
        alarms.append("（" + "、".join(changed) + "比上次改过，偏移可能是我们自己的改动）")
    head = f"canary {len(IDS)} 条视频，历史 {len(hist)} 次运行；" + ("⚠️ " + "；".join(alarms) if alarms else "无告警")
    return "\n".join([head] + out)


def main():
    a = sys.argv[1:] or ["report"]
    if a[0] == "run":
        sys.path.insert(0, HERE)
        import v2o_gateway as gateway
        if not gateway.alive():  # 先查网关：不在就别跑 bench，也不写历史
            print(f"网关不可用（{gateway.root()} 连不上），canary 没有运行；{gateway.START_HINT}后重跑", file=sys.stderr)
            sys.exit(6)
        n = int(a[a.index("--runs") + 1]) if "--runs" in a else 1
        for i in range(n):
            out = f"{CACHE}/canary/{time.strftime('%Y%m%d-%H%M%S')}"
            p = subprocess.run(["python3", f"{HERE}/v2o_bench.py", out, *IDS, "-j", str(len(IDS))])
            rows = rows_from_bench(out, "live")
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
    elif a[0] == "report":
        print(report(load()))
    else:
        print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main()
