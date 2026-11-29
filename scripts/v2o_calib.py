#!/usr/bin/env python3
"""定标验证（第三轮评审 C）：全部调用现行 v2o_lint，不重写规则，不调模型。

用法: V2O_VAULT=<vault> V2O_CACHE=<缓存> python3 scripts/v2o_calib.py [hy4 笔记目录…] > 报告.md
基线 = vault 里 V2O_CALIB_BEFORE（默认 2026-11-27）及以前、在缓存里找得到字幕的笔记（Claude 写的）；
hy4 样本 = 给定目录下各子目录的 note.md（同目录要有 transcript.md / ctx.json，即 v2o_bench.py 的输出）。
输出四节：1 交换负对照  2 时间切分留出重新定参  3 分层通过率（时长/字幕语言/题材 × Claude/hy4）
          4 浅化削弱（删依据子条 / 每块只留首句）下各深度指标的 AUC、误拦、检出。
"""
import collections, glob, itertools, json, math, os, re, statistics, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import v2o_lint as L

VAULT = os.path.expanduser(os.environ.get("V2O_VAULT", "~/Documents/Obsidian"))
CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))
BEFORE = os.environ.get("V2O_CALIB_BEFORE", "2026-11-27")


def baselines():
    out = []
    for f in sorted(glob.glob(VAULT + "/*.md")):
        if os.path.basename(f)[:10] > BEFORE:
            continue
        t = open(f, encoding="utf-8", errors="ignore").read()
        m = re.search(r'^source:\s*"?([^"\n]+)', t, re.M)
        if not m:
            continue
        k = re.search(r"(BV\w{10})", m[1]) or re.search(r"v=([\w-]{11})", m[1])
        d = glob.glob(f"{CACHE}/*{k[1]}*/transcript.md") if k else []
        if d:
            out.append((f, os.path.dirname(d[0])))
    return out


def hy4_notes():
    return [(f, os.path.dirname(f)) for d in sys.argv[1:] for f in sorted(glob.glob(f"{d}/**/note.md", recursive=True))]

BASE = [(open(f, encoding="utf-8").read(), W, os.path.basename(f)[:10]) for f, W in baselines()]
HY4 = [(open(f, encoding="utf-8").read(), W, "") for f, W in hy4_notes()]
DEFAULT = dict(L.LIMITS)


def wilson(k, n, z=1.96):
    if not n:
        return (0, 0)
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0, c - h), min(1, c + h))


def fmt(k, n):
    a, b = wilson(k, n)
    return f"{k}/{n} ({k / n:.0%}, 95%CI {a:.0%}–{b:.0%})" if n else "0/0"


def auc(pos, neg):  # P(score(pos) > score(neg))：pos 应更高
    if not pos or not neg:
        return float("nan")
    s = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return s / (len(pos) * len(neg))


# ---------- 笔记级削弱 ----------
def blocks(body):
    """[(start_idx, end_idx, first_ts_sec)]：知识点块 = '- **' 行 + 其后缩进行。"""
    lines = body.split("\n"); out = []; i = 0
    while i < len(lines):
        if re.match(r"^- \*\*", lines[i]):
            j = i + 1
            while j < len(lines) and lines[j].startswith("  "):
                j += 1
            m = L.TS.search("\n".join(lines[i:j]))
            out.append((i, j, L.to_sec(m[1]) if m else None))
            i = j
        else:
            i += 1
    return lines, out


def split(note):
    if note.startswith("---"):
        a, b, c = note.split("---", 2)
        return "---" + b + "---", c
    return "", note


def ablate(note, mode, dur):
    head, body = split(note)
    lines, bl = blocks(body)
    drop, shallow = set(), set()
    if mode in ("后半截掉", "只剩前1/3", "中间挖空1/3"):
        keep = {"后半截掉": lambda t: t <= dur / 2, "只剩前1/3": lambda t: t <= dur / 3,
                "中间挖空1/3": lambda t: not (dur / 3 < t <= 2 * dur / 3)}[mode]
        for i, j, t in bl:
            if t is not None and not keep(t):
                drop.update(range(i, j))
        lines = [ln for k, ln in enumerate(lines) if k not in drop]
        body = L.TS.sub(lambda m: m[0] if keep(L.to_sec(m[1])) else "", "\n".join(lines))
        return head + body
    if mode == "隔一删一":
        for n, (i, j, t) in enumerate(bl):
            if n % 2:
                drop.update(range(i, j))
    if mode == "删依据子条":  # 浅化：保留知识点标题行，删掉依据/局限等缩进子条
        for i, j, t in bl:
            drop.update(range(i + 1, j))
    if mode == "每块只留首句":
        for i, j, t in bl:
            drop.update(range(i + 1, j)); shallow.add(i)
    out = []
    for k, ln in enumerate(lines):
        if k in drop:
            continue
        if k in shallow:
            m = re.match(r"^(- \*\*.+?\*\*[：:]?)(.*)$", ln)
            if m:
                mt = L.TS.search(ln)
                ts = mt[0] if mt else ""
                first = re.split(r"[。；;！？]", m[2])[0]
                ln = f"{m[1]}{L.TS.sub('', first).strip()} {ts}".rstrip()
        out.append(ln)
    return head + "\n".join(out)


def dur_of(W):
    return L.load_work(W)[2]


def flags(note, W):
    issues, st = L.lint(note, W)
    tr, lines, dur = L.load_work(W)
    c, cst = L.cites(note, tr, lines)
    return {"under": st["under_score"] > 0, "under_score": st["under_score"], "ground_n": st["ground_n"],
            "cite_bad": cst["cite_bad"], "misplaced": cst["misplaced"], "ts_n": len(st["timestamps"]),
            "kp": st["knowledge_points"], "chars": st["body_chars"]}


# ---------- 深度指标（知识点块级） ----------
CAMEL = L.CAMEL
GENERIC = None


def cjk_bigrams(s):
    return {r[i:i + 2] for r in re.findall(r"[一-鿿]+", s) for i in range(len(r) - 1)}


def generic():
    global GENERIC
    if GENERIC is None:
        df = collections.Counter()
        for n, W, _ in BASE:
            df.update(cjk_bigrams(L.body_of(n)))
        GENERIC = {g for g, c in df.items() if c > len(BASE) * 0.3}
    return GENERIC


def depth(note, W):
    tr, lines, dur = L.load_work(W)
    ref_nums = L.num_values(tr); ref_words = {w.lower() for w in re.findall(CAMEL, L.deaccent(tr))}
    _, body = split(note)
    lns, bl = blocks(body)
    G = generic()
    anch, big, chars = [], [], []
    for i, j, t in bl:
        if t is None:
            continue
        text = L.TS.sub("", "\n".join(lns[i:j]))
        win = " ".join(y for x, y in lines if t - 120 <= x <= t + 360)
        wn, ww = L.num_values(win), {w.lower() for w in re.findall(CAMEL, L.deaccent(win))}
        a = [v for v in L.num_values(text) if v >= 10 and v in ref_nums and v in wn]
        a += [w for w in {w.lower() for w in re.findall(CAMEL, L.deaccent(text))}
              if len(w) >= 3 and w in ref_words and w not in L.COMMON and w in ww]
        anch.append(len(a))
        big.append(len((cjk_bigrams(text) & cjk_bigrams(win)) - G))
        chars.append(len(re.sub(r"\s", "", text)))
    if not anch:
        return None
    return {"anchor_med": statistics.median(anch), "zero_anchor_share": sum(1 for x in anch if x == 0) / len(anch),
            "bigram_med": statistics.median(big), "chars_med": statistics.median(chars)}


def lang(W):
    try:
        s = json.load(open(f"{W}/ctx.json")).get("subtitle") or {}
    except Exception:
        s = {}
    l = (s.get("lang") or "").lower()
    return "zh" if l.startswith("zh") else "en" if l.startswith("en") else ("asr" if s.get("kind") == "asr" else l or "?")


def band(d):
    m = d / 60
    return "<20分" if m < 20 else "20–45分" if m < 45 else "45–90分" if m < 90 else "≥90分"


def genre(note):
    return "叙事拆解" if "叙事拆解" in note.split("\n# ", 1)[-1][:200] or "叙事拆解" in note[:400] else "其他"


def main():
    R = []
    # 1 交换负对照：笔记 A 配字幕 B（B 取时长最接近的另一条，覆盖窗口数相近，只考验「内容对不对得上」）
    R.append("## 1 交换负对照（笔记 A × 字幕 B，B=时长最接近的另一视频）")
    durs = [(dur_of(W), k) for k, (n, W, _) in enumerate(BASE)]
    order = [k for _, k in sorted(durs)]
    rows = []
    for pos, k in enumerate(order):
        b = order[pos + 1] if pos + 1 < len(order) else order[pos - 1]
        n, W, _ = BASE[k]; Wb = BASE[b][1]
        o, s = flags(n, W), flags(n, Wb)
        rows.append((o, s))
    for key, lab in (("cite_bad", "时间戳不在字幕行首"), ("misplaced", "锚点错位"), ("ground_n", "事实问题数"), ("under_score", "覆盖问题")):
        po = [s[key] for o, s in rows]; ne = [o[key] for o, s in rows]
        R.append(f"- {lab}: 原配 中位 {statistics.median(ne):g} → 交换 中位 {statistics.median(po):g}；AUC {auc(po, ne):.2f}")
    fr = lambda d: d["cite_bad"] / max(1, d["ts_n"])
    po = [fr(s) for o, s in rows]; ne = [fr(o) for o, s in rows]
    R.append(f"- 时间戳落空比例: 原配 中位 {statistics.median(ne):.0%} → 交换 中位 {statistics.median(po):.0%}；AUC {auc(po, ne):.2f}")
    anyf = lambda d: d["under"] or d["cite_bad"] > 0 or d["misplaced"] > 0
    R.append(f"- 任一（覆盖/落空/错位）报警：原配 {fmt(sum(anyf(o) for o, s in rows), len(rows))}，交换 {fmt(sum(anyf(s) for o, s in rows), len(rows))}")
    thr = lambda d: fr(d) >= 0.3
    R.append(f"- 「落空 ≥30%」：原配 {fmt(sum(thr(o) for o, s in rows), len(rows))}，交换 {fmt(sum(thr(s) for o, s in rows), len(rows))}")

    # 2 时间切分留出：最早 25 篇重新网格定参，最新 12 篇检验
    R.append("\n## 2 时间切分留出（按笔记日期：最早 25 篇定参 → 最新 12 篇检验，用现行 lint 的 under）")
    srt = sorted(range(len(BASE)), key=lambda k: BASE[k][2])
    tr_i, te_i = srt[:25], srt[25:]
    MODES = ("后半截掉", "只剩前1/3", "中间挖空1/3", "隔一删一")
    cache = {}

    def under_flag(k, mode, P):
        n, W, _ = BASE[k]
        key = (k, mode, tuple(sorted(P.items())))
        if key not in cache:
            L.LIMITS.update(DEFAULT); L.LIMITS.update(P)
            note = n if mode is None else ablate(n, mode, dur_of(W))
            cache[key] = L.lint(note, W)[1]["under_score"] > 0
            L.LIMITS.update(DEFAULT)
        return cache[key]
    grid = [dict(WIN_SEC=w, WIN_KP=k, GAP_MAX=g, KP_BASE=b) for w, k, g, b in
            itertools.product((300, 600, 900), (1, 2), (300, 480, 600, 900), (0, 14))]
    best = None
    for P in grid:
        pas = sum(not under_flag(k, None, P) for k in tr_i) / len(tr_i)
        if pas < 0.9:
            continue
        blk = statistics.mean(sum(under_flag(k, m, P) for k in tr_i) / len(tr_i) for m in MODES)
        if best is None or blk > best[0] + 1e-9:
            best = (blk, pas, P)
    cur = {k: DEFAULT[k] for k in ("WIN_SEC", "WIN_KP", "GAP_MAX", "KP_BASE")}
    if best:
        R.append(f"- 训练集选出：{best[2]}（训练通过 {best[1]:.0%}，平均拦截 {best[0]:.0%}）；现行：{cur}")
        for name, P in (("训练集选出", best[2]), ("现行", cur)):
            R.append(f"- {name} 在留出 12 篇：基线通过 {fmt(sum(not under_flag(k, None, P) for k in te_i), len(te_i))}；拦截 " +
                     "，".join(f"{m} {sum(under_flag(k, m, P) for k in te_i)}/{len(te_i)}" for m in MODES))
    else:
        R.append("- 训练集上没有任何参数组合让基线通过率 ≥90%")

    # 3 分层：现行规则下 Claude 基线与 hy4 的通过率
    R.append("\n## 3 分层通过率（现行规则，覆盖类 under_score=0 记通过）")
    def strat(items, tag):
        out = collections.defaultdict(lambda: [0, 0])
        for n, W, _ in items:
            ok = L.lint(n, W)[1]["under_score"] == 0
            for dim, v in (("时长", band(dur_of(W))), ("字幕", lang(W)), ("题材", genre(n)), ("全部", "")):
                out[(dim, v)][0] += ok; out[(dim, v)][1] += 1
        return out
    sb, sh = strat(BASE, "Claude"), strat(HY4, "hy4")
    R.append("| 层 | Claude 基线 | hy4 |\n|---|---|---|")
    for key in sorted(set(sb) | set(sh)):
        a, b = sb.get(key, [0, 0]), sh.get(key, [0, 0])
        R.append(f"| {key[0]} {key[1]} | {fmt(*a)} | {fmt(*b)} |")

    # 4 浅化削弱 + 深度指标
    R.append("\n## 4 浅化削弱与深度指标（预设验收：两种浅化 AUC ≥0.9，且 Claude 基线误拦 ≤10%）")
    sh_modes = ("删依据子条", "每块只留首句")
    base_lint = [flags(n, W) for n, W, _ in BASE]
    for m in sh_modes:
        fl = [flags(ablate(n, m, dur_of(W)), W) for n, W, _ in BASE]
        R.append(f"- 现行 lint 对「{m}」的覆盖类拦截：{fmt(sum(f['under'] for f in fl), len(fl))}；"
                 f"知识点中位 {statistics.median(f['kp'] for f in base_lint):g}→{statistics.median(f['kp'] for f in fl):g}，"
                 f"字数中位 {statistics.median(f['chars'] for f in base_lint):g}→{statistics.median(f['chars'] for f in fl):g}")
    D0 = [depth(n, W) for n, W, _ in BASE]
    DH = [depth(n, W) for n, W, _ in HY4]
    DS = {m: [depth(ablate(n, m, dur_of(W)), W) for n, W, _ in BASE] for m in sh_modes}
    metrics = (("anchor_med", 1, "块内已核实锚点中位数"), ("zero_anchor_share", -1, "零锚点块占比（越低越好）"),
               ("bigram_med", 1, "块与引用窗口共有非泛化二元组中位数"), ("chars_med", 1, "块字数中位数（对照：最朴素的长度）"))
    R.append("| 指标 | AUC 删依据 | AUC 只留首句 | 阈值（基线第10百分位） | 基线误拦 | hy4 被拦 | 浅化检出 删依据/首句 | 达标 |\n|---|---|---|---|---|---|---|---|")
    for key, sign, lab in metrics:
        v0 = [d[key] * sign for d in D0 if d]; vh = [d[key] * sign for d in DH if d]
        aucs, det = [], []
        thr = sorted(v0)[max(0, int(len(v0) * 0.1) - 1)] if v0 else 0  # 低于阈值判浅
        for m in sh_modes:
            vs = [d[key] * sign for d in DS[m] if d]
            aucs.append(auc(v0, vs)); det.append(f"{sum(x < thr for x in vs)}/{len(vs)}")
        fp = sum(x < thr for x in v0); hb = sum(x < thr for x in vh)
        okk = all(a >= 0.9 for a in aucs) and fp / len(v0) <= 0.1
        R.append(f"| {lab} | {aucs[0]:.2f} | {aucs[1]:.2f} | {thr * sign:g} | {fp}/{len(v0)} | {hb}/{len(vh)} | {' / '.join(det)} | {'✅' if okk else '❌'} |")
    # 时间切分：阈值只用最早 25 篇定，检验最新 12 篇
    R.append("\n时间切分（阈值用最早 25 篇定，最新 12 篇检验）：")
    for key, sign, lab in metrics:
        tr_v = sorted(D0[k][key] * sign for k in tr_i if D0[k])
        thr = tr_v[max(0, int(len(tr_v) * 0.1) - 1)]
        te0 = [D0[k][key] * sign for k in te_i if D0[k]]
        dets = [sum(DS[m][k][key] * sign < thr for k in te_i if DS[m][k]) for m in sh_modes]
        R.append(f"- {lab}：留出基线误拦 {fmt(sum(x < thr for x in te0), len(te0))}；浅化检出 删依据 {dets[0]}/{len(te_i)}、首句 {dets[1]}/{len(te_i)}")
    # 语言分层：深度指标在英文字幕上的区分度
    R.append("\n按字幕语言看 AUC（删依据子条）：")
    for lg in ("zh", "en", "asr"):
        idx = [k for k, (n, W, _) in enumerate(BASE) if lang(W) == lg and D0[k] and DS["删依据子条"][k]]
        if len(idx) < 3:
            continue
        R.append(f"- {lg}（{len(idx)} 篇）：" + "，".join(
            f"{lab[:8]} {auc([D0[k][key] * sign for k in idx], [DS['删依据子条'][k][key] * sign for k in idx]):.2f}"
            for key, sign, lab in metrics))
    print("\n".join(R))


if __name__ == "__main__":
    main()
