#!/usr/bin/env python3
"""v2o 笔记质量 lint（确定性，不调模型）

用法: v2o_lint.py <note.md> [<工作目录>] [--json]
检查三类问题，供 v2o_llm.py 的修订轮使用：
  over   啰嗦：补充过多、套话、近似重复句、callout 超额
  under  过短（需给工作目录）：正文字数低于字幕的一定比例、有时段没被任何时间戳引用
  ground 事实锚定（需给工作目录）：数字、外文词、带「·」的人名在字幕里找不到，且该行没标「补充/待核实」
退出码: 0 达标 / 1 有问题（stdout 逐条列出）
阈值可用环境变量覆盖：V2O_LINT_SUPP_MAX 等，见 LIMITS。
"""
import json, os, re, sys

LIMITS = {
    "SUPP_MAX": 15,          # 「补充」出现次数上限
    "DUP_SIM": 0.6,          # 近似重复句：字符二元组 Jaccard 阈值
    "DUP_MAX": 2,            # 允许的近似重复句对数
    "CALLOUT_PER_SECTION": 1,  # 每个 ### 小节内 warning / example 各自上限
    "PHRASE_MAX": 3,         # 单个套话的出现次数上限
    "LINE_MAX": 110,         # 单条列表项字数上限（去掉时间戳后）
    "MIN_PER_MIN": 80,       # 正文参考字数 = 视频分钟数 × 该值（3000–10000）；只记录，不触发修订 …
    "MIN_FLOOR": 3000,       # （实测：笔记长度基本不随时长增长，2 小时以上的视频永远到不了按时长算的下限）
    "MIN_CAP": 10000,
    # 以下覆盖与深度阈值用 37 篇 Claude 写的 vault 笔记定标（docs/ROADMAP.md 阶段 D）：
    "WIN_SEC": 600,          # 覆盖时段固定 10 分钟（时长 / 10 分钟取整，至少 1 段）
    "WIN_KP": 1,             # 每个时段至少几个知识点（以知识点块里的第一个时间戳归段）
    "GAP_MAX": 480,          # 连续无引用的跨度上限（秒），不随时长放大
    "KP_BASE": 14,           # 知识点下限 = min(KP_CAP, KP_BASE + KP_PER_MIN × 分钟, 分钟)
    "KP_PER_MIN": 0.05,
    "KP_CAP": 25,
    "KP_CHARS_MIN": 80,  # 知识点块字数中位数下限（第三轮 C 定标：Claude 基线误拦 1/37、hy4 0/30；只留首句 37/37、删依据子条 26/37 拦下）
    "LINKS_MAX": 30,         # 双链超过这个数就确定性裁剪 …
    "LINKS_KEEP": 25,        # … 裁到这个数
}
for k in LIMITS:
    v = os.environ.get(f"V2O_LINT_{k}")
    if v:
        LIMITS[k] = type(LIMITS[k])(v)

BOILER = ["不可证伪", "无法外部", "需外部", "没有可核对", "无可核对", "无法核验", "无法复核",
          "难以复核", "未见可核对", "缺少可验证", "只来自讲述者", "来自单一叙述", "均为讲述者"]
TS = re.compile(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\](\([^)]*\))?")
GROUND_OK = ("补充", "待核实", "推断")  # 行内有这些标记，说明作者已声明不是字幕原话
COMMON = {"ai", "agi", "asr", "ceo", "url", "pdf", "ufo", "id", "app", "api", "vs", "youtube", "tiktok", "bilibili",
          "github", "google", "apple", "openai", "chatgpt", "gpt", "obsidian", "canvas"}  # 通用缩写不算事实


def body_of(note):
    return note.split("---", 2)[-1] if note.startswith("---") else note


def sentences(text):
    text = TS.sub("", text)
    text = re.sub(r"[>*#|\-\[\]]", " ", text)
    return [s.strip() for s in re.split(r"[。！？；\n]", text) if len(s.strip()) >= 15]


def bigrams(s):
    s = re.sub(r"\s", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def to_sec(t):
    s = 0
    for x in t.split(":"):
        s = s * 60 + int(x)
    return s


def hms(sec):
    """与字幕一致的时间写法：不到 1 小时 mm:ss，否则 h:mm:ss（不能写成 151:48，模型会照抄）。"""
    sec = int(sec)
    h, m, x = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{x:02d}" if h else f"{m:02d}:{x:02d}"


def norm(s):
    return re.sub(r"[\s·•・\-]", "", s).lower()


def load_work(W):
    """读工作目录里的字幕与时长。返回 (transcript, [(秒, 文本)], 时长秒)。"""
    tr = open(os.path.join(W, "transcript.md"), encoding="utf-8").read()
    lines = [(to_sec(m[1]), m[2]) for m in re.finditer(r"^\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*(.*)$", tr, re.M)]
    dur = 0
    try:
        dur = int(json.load(open(os.path.join(W, "ctx.json"), encoding="utf-8")).get("duration_sec") or 0)
    except (OSError, ValueError):
        pass
    return tr, lines, dur or (lines[-1][0] + 60 if lines else 0)


def kp_blocks(body):
    """知识点块：「- **」开头的行加其后的缩进子条。返回 [[行, …], …]。"""
    out, cur = [], None
    for ln in body.splitlines():
        if re.match(r"^- \*\*", ln):
            cur = [ln]; out.append(cur)
        elif cur is not None and ln.startswith("  "):
            cur.append(ln)
        else:
            cur = None
    return out


def kp_times(body):
    """每个知识点块的第一个时间戳（秒）。"""
    return [to_sec(m[1]) for m in (TS.search("\n".join(b)) for b in kp_blocks(body)) if m]


def kp_chars_median(body):
    """带时间戳的知识点块去掉时间戳和空白后的字数中位数；没有这样的块返回 None。"""
    n = sorted(len(re.sub(r"\s", "", TS.sub("", "\n".join(b)))) for b in kp_blocks(body) if TS.search("\n".join(b)))
    return (n[len(n) // 2] if len(n) % 2 else (n[len(n) // 2 - 1] + n[len(n) // 2]) / 2) if n else None


def under(note, tr, lines, dur):
    """覆盖与深度检查。返回 (问题列表, 补写材料 [(起, 止, 字幕原文)], 统计)。
    - 每 10 分钟时段至少 WIN_KP 个知识点；连续无引用 ≤ GAP_MAX 秒；
    - 知识点总数 ≥ min(KP_CAP, KP_BASE + KP_PER_MIN×分钟, 分钟)；
    - 知识点块字数中位数 ≥ KP_CHARS_MIN（拦「数量够但每条都浅」）；
    - 正文字数只记录（need_chars），不算问题。
    定标：Claude 基线 97% 通过；「删掉后半」「只留前 1/3」100% 拦下，「挖空中间 1/3」84%，「隔一删一」81%（由知识点下限拦）。"""
    body = body_of(note)
    issues, st = [], {"thin": [], "big_gaps": [], "windows": 0, "kp_short": 0, "kp_shallow": 0,
                      "need_chars": int(min(LIMITS["MIN_CAP"], max(LIMITS["MIN_FLOOR"], LIMITS["MIN_PER_MIN"] * dur / 60)))}
    if not (dur and lines):
        return issues, [], st
    used = sorted({to_sec(m[1]) for m in TS.finditer(body)})
    kps = kp_times(body)
    n = max(1, round(dur / LIMITS["WIN_SEC"]))
    win = dur / n
    wins = []
    for i in range(n):
        a, b = i * win, (i + 1) * win
        txt = "".join(f"[{hms(x)}] {y}\n" for x, y in lines if a <= x < b)
        if txt.strip():
            wins.append((sum(1 for t in kps if a <= t < b), a, b, txt))
    st["windows"] = len(wins)
    thin = [w for w in wins if w[0] < LIMITS["WIN_KP"]]
    st["thin"] = [(a, b) for _, a, b, _ in thin]
    if thin:
        issues.append("这些时段没有任何知识点，补写该时段的论点：" + "、".join(f"{hms(a)}–{hms(b)}" for _, a, b, _ in thin))
    pts = [0] + used + [dur]
    st["big_gaps"] = [(x, y) for x, y in zip(pts, pts[1:]) if y - x > LIMITS["GAP_MAX"]]
    if st["big_gaps"]:
        issues.append(f"这些区间超过 {LIMITS['GAP_MAX'] // 60} 分钟没有任何引用：" +
                      "、".join(f"{hms(x)}–{hms(y)}" for x, y in st["big_gaps"]))
    m = dur / 60
    need_kp = int(min(LIMITS["KP_CAP"], LIMITS["KP_BASE"] + LIMITS["KP_PER_MIN"] * m, m))
    st["need_kp"] = need_kp
    if len(kps) < need_kp:
        st["kp_short"] = 1
        issues.append(f"知识点只有 {len(kps)} 个，{int(m)} 分钟的视频至少应有 {need_kp} 个：从下附字幕里补写遗漏的论点。")
    med = kp_chars_median(body)
    st["kp_chars_med"] = med
    if med is not None and med < LIMITS["KP_CHARS_MIN"]:  # 数量够但每条都浅：多数知识点只有标题一句
        st["kp_shallow"] = 1
        issues.append(f"知识点平均只有 {med:g} 字，多数只有一句标题：给每个知识点补上「依据/例子」和「适用条件与局限」子条。")
    # 补写材料：先给空时段和长空白所在时段，再给知识点最稀的时段
    gap_wins = [w for w in wins if any(x < w[2] and y > w[1] for x, y in st["big_gaps"])]
    pick = thin + [w for w in gap_wins if w not in thin]
    if st["kp_short"]:
        pick += [w for w in sorted(wins, key=lambda w: w[0]) if w not in pick]
    material = [(a, b, txt) for _, a, b, txt in pick[:4]]
    return issues, material, st


def kp_titles(note):
    return [re.sub(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", r"\1", m) for m in re.findall(r"^- \*\*(.+?)\*\*", body_of(note), re.M)]


def links(note):
    return list(dict.fromkeys(m.strip() for m in re.findall(r"\[\[([^\]|#]+)", body_of(note))))


NARRATIVE_MARK = re.compile(r"不是已核实的?事实")


def fix_title(note):
    """叙事类笔记（正文有「……的说法，不是已核实事实」免责声明）的标题统一以「叙事拆解」结尾。
    hy4 能判对类型（写了免责声明），但标题常写成「……叙事」「……说法整理」：实测 7 次里只有 3 次合规，
    提示词加了「必须以『的叙事拆解』结尾」后反而 0/3，所以改为确定性补齐。返回 (新笔记, (旧标题, 新标题) 或 None)。"""
    if not note.startswith("---") or not NARRATIVE_MARK.search(body_of(note)):
        return note, None
    m = re.search(r'^title:[ \t]*("?)(.+?)\1[ \t]*$', note, re.M)
    if not m or "叙事拆解" in m[2]:  # 已在标题任意位置出现就不动，避免「叙事拆解：……叙事拆解」
        return note, None
    old = m[2]
    if old.endswith("叙事"):
        new = old + "拆解"
    else:
        new = re.sub(r"的?(完整)?说法(整理|梳理|汇总|全记录)?$", "说法", old) + "的叙事拆解"
    note = note[:m.start(2)] + new + note[m.end(2):]
    note = re.sub(r"^# " + re.escape(old) + r"[ \t]*$", lambda _: "# " + new, note, count=1, flags=re.M)
    return note, (old, new)


def trim_links(note, keep=()):
    """双链超过 LINKS_MAX 时确定性裁剪到 LINKS_KEEP。优先级：「相关笔记」节和 keep（vault 已有笔记）
    → 知识点标题里的链接（按出现顺序）→ 其余（按出现顺序）。超出的去掉 [[ ]]，只留文字。
    返回 (新笔记, 被去掉的链接)。"""
    names = links(note)
    if len(names) <= LIMITS["LINKS_MAX"]:
        return note, []
    body = body_of(note)
    head = note[:len(note) - len(body)]
    rel = body.split("## 相关笔记", 1)
    first = [n for n in names if n in set(keep)]
    if len(rel) == 2:
        first += [x.strip() for x in re.findall(r"\[\[([^\]|#]+)", rel[1])]
    titles = [x.strip() for m in re.findall(r"^- \*\*(.+?)\*\*", body, re.M) for x in re.findall(r"\[\[([^\]|#]+)", m)]
    kept = []
    for n in list(dict.fromkeys(first + titles + names)):
        if len(kept) >= LIMITS["LINKS_KEEP"]:
            break
        kept.append(n)
    drop = [n for n in names if n not in kept]
    for n in drop:
        body = re.sub(r"\[\[" + re.escape(n) + r"(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]", lambda m: m[1] or n, body)
    return head + body, drop


CN_DIG = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNIT = {"十": 10, "百": 100, "千": 1000}
BIG = {"万": 10 ** 4, "亿": 10 ** 8, "萬": 10 ** 4, "億": 10 ** 8}
UNIT = {"万": 1e4, "萬": 1e4, "亿": 1e8, "億": 1e8, "千": 1e3, "百": 1e2, "k": 1e3, "K": 1e3, "M": 1e6, "B": 1e9}
# 音译外国人名常用字：近形人名检查只在三个字都属于这个集合时才比对，避免普通词组误报
TRANSLIT = set("巴菲丰芳风特斯克罗琼伊阿尔德里诺莫瓦维威尼纳卡拉马汉森逊顿登布普格吉基奇约翰乔治姆詹埃艾奥欧乌兰伦林利莉"
               "丽娜妮塔泰托多杜迪蒂默墨米密曼蒙门梅迈麦玛萨塞赛索苏帕佩皮彼波泊哈赫亨霍胡希西谢夏肖什沙舍施舒费弗福"
               "夫法凡范芬科柯可库奎坎肯金加盖戈古贾捷齐茨兹泽扎宰赞佐琴钦图洛雷蕾瑞芮鲁路露卢罗勒莱赖朗")


def cn_num(s):
    """中文数字串 → 数值：四千、一万五（=15000）、三百万、二零二七（逐位）。解析不了返回 None。"""
    if not s:
        return None
    if all(c in CN_DIG for c in s):
        return int("".join(str(CN_DIG[c]) for c in s)) if len(s) > 1 else CN_DIG[s]
    total, sec, num, last_unit = 0, 0, 0, 1
    for c in s:
        if c in CN_DIG:
            num = CN_DIG[c]
        elif c in CN_UNIT:
            sec += (num or 1) * CN_UNIT[c]; num = 0; last_unit = CN_UNIT[c]
        elif c in BIG:
            total += (sec + num) * BIG[c]; sec = num = 0; last_unit = BIG[c]
        else:
            return None
    if num and last_unit >= 100 and s[-1] in CN_DIG and s[-2] not in "零〇":
        num *= last_unit // 10  # 口语省略末位单位：一万五 = 15000、三千二 = 3200
    return total + sec + num


def num_values(text):
    """文本里出现的所有数值（阿拉伯数字含 万/亿 单位、去千分位逗号；中文数字）。"""
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    vals = set()
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*([万萬亿億千百]|[kKMB](?![A-Za-z]))?", text):
        v = float(m[1])
        vals.add(v)
        if m[2]:
            vals.add(round(v * UNIT[m[2]], 6))
    for m in re.finditer(r"[零〇一二两三四五六七八九十百千万亿萬億]+", text):
        v = cn_num(m[0])
        if v is not None:
            vals.add(float(v))
    return vals


CAMEL = r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])"


def deaccent(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def ground(note, tr, ctx=None):
    """事实锚定（确定性）。返回 [(可疑词, 所在行)]：
    - 数字按数值比较（含中文数字、万/亿、千分位逗号），不再用子串；
    - 外文词按词比较（去变音符），短语里任一词字幕里没有就报；
    - 带「·」的人名在字幕里找不到；
    - 近形音译人名（巴菲特 vs 字幕里反复出现的巴丰特），补充/待核实行也查。
    参照文本 = 字幕 + ctx 里的标题、频道、简介。"""
    ref = tr + "\n" + " ".join(str((ctx or {}).get(k) or "") for k in ("title", "channel", "description"))
    refn = norm(re.sub(r"(?<=\d),(?=\d{3})", "", ref))
    ref_nums = num_values(ref)
    ref_words = {w.lower() for w in re.findall(CAMEL, deaccent(ref))}
    grams = {}
    for run in re.findall(r"[\u4e00-\u9fff]+", tr):
        for i in range(len(run) - 2):
            grams[run[i:i + 3]] = grams.get(run[i:i + 3], 0) + 1
    miss = []
    for line in body_of(note).splitlines():
        if line.startswith("#"):
            continue
        l = re.sub(r"\]\([^)]*\)", "]", line)
        l = TS.sub("", l)
        l = re.sub(r"\[\[[^\]]*\]\]|\[![a-z]+\]|`[^`]*`|https?://\S+", "", l)
        l = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", "", l)  # 时长、未加括号的时间
        toks = []
        if not any(k in line for k in GROUND_OK):  # 补充/待核实行：作者已声明不是字幕原话，只做近形检查
            for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)(\s*[万萬亿億]|[kKMB](?![A-Za-z])|)", re.sub(r"(?<=\d),(?=\d{3})", "", l)):
                v = round(float(m[1]) * UNIT.get(m[2].strip(), 1), 6)  # 带单位按换算后的值比
                # 口语常省略 k：字幕「15.7」、笔记「15700」
                unit = m[2].strip()
                omit_k = ((not unit and v >= 1000 and (v / 1000) % 1 and round(v / 1000, 6) in ref_nums)
                          or (unit in ("k", "K", "M", "B") and float(m[1]) in ref_nums))  # 英文口语常省略量级
                # 年.月 写法：笔记「2026.1」、字幕「2026年1月」（2026-12-03 canary 每轮误报）——年份在字幕里就算有据
                ym = not unit and re.fullmatch(r"((?:19|20)\d{2})\.(0?[1-9]|1[0-2])", m[1])
                if ym and float(ym[1]) in ref_nums:
                    continue
                if v >= 10 and v not in ref_nums and not omit_k:
                    toks.append(m[0].strip())
            for ph in re.findall(r"[A-Za-z][A-Za-z\-]*(?: [A-Za-z][A-Za-z\-]*)*", deaccent(l)):
                words = [w.lower() for w in re.findall(CAMEL, ph)]  # 两侧同样拆驼峰：TikTokLive = TikTok live
                if ph.lower() not in COMMON and any(len(w) >= 3 and w not in ref_words and w not in COMMON for w in words):
                    toks.append(ph)
            for m in re.finditer(r"([\u4e00-\u9fff]{1,6})·([\u4e00-\u9fff]{1,6})", l):
                h, t = m[1], m[2]  # 正则会把前后的普通汉字也吞进来，取「姓的尾部+名的头部」任一组合命中即可
                if not any(h[-i:] + t[:j] in refn for i in range(1, min(4, len(h)) + 1) for j in range(1, min(4, len(t)) + 1)
                           if i + j >= 3):
                    toks.append(m[0])
        for run in re.findall(r"[\u4e00-\u9fff]+", l):
            for i in range(len(run) - 2):
                g = run[i:i + 3]
                if g in grams or not all(c in TRANSLIT for c in g):
                    continue
                if i and run[i - 1:i + 2] in grams:  # 从已知词中间截出来的（克什米尔|密）不是人名
                    continue
                k = l.find(g)
                if "待核实" in re.split(r"[。；;]", l[k:])[0]:  # 同一分句里已标待核实：作者已经自己标出来了
                    continue
                for pos in range(3):
                    alt = [k for k, n in grams.items() if n >= 2 and k[:pos] == g[:pos] and k[pos + 1:] == g[pos + 1:]
                           and k[pos] in TRANSLIT]
                    if alt:
                        toks.append(g)
                        line = f"字幕里是「{alt[0]}」：{line.strip()}"
                        break
        miss += [(x, line.strip()[:60]) for x in dict.fromkeys(toks)]
    return miss


def snap_cites(note, lines, tol=None):
    """4a 的确定性修复（2026-12-03，nemotron-550b 常把 [01:37] 写成 [01:50]）：
    正文里离最近字幕行首 5 秒以上、tol 秒以内的引用，吸附到那个行首（链接里的 t= 一起改）。超出 tol 的不动，留给 cites() 报。
    返回 (新笔记, [(原, 新), …])。只改正文，不碰 frontmatter。"""
    tol = float(os.environ.get("V2O_SNAP_TOL", "30")) if tol is None else tol
    starts = sorted({int(t) for t, _ in lines})
    if not starts or tol <= 5:
        return note, []
    head, body = "", note
    if note.startswith("---"):
        parts = note.split("---", 2)
        if len(parts) == 3:
            head, body = "---" + parts[1] + "---", parts[2]
    moved = []

    def fix(m):
        sec = to_sec(m[1])
        near = min(starts, key=lambda x: abs(x - sec))
        if not 5 < abs(near - sec) <= tol:
            return m[0]
        new = hms(near)
        moved.append((m[1], new))
        link = re.sub(r"([?&#]t=)\d+s?", lambda k: f"{k[1]}{near}", m[2]) if m[2] else ""
        return f"[{new}]{link}"

    body = TS.sub(fix, body)
    return head + body, moved


def cites(note, tr, lines):
    """引用时间戳核对（确定性）。返回 (问题列表 [(标记, 说明)], 统计)。
    4a 每个引用时间必须是字幕行首出现过的时间（±5 秒；实测 hy4 笔记 99% 的引用都是行首，造假或平移会落空）；
    4b 知识点里的锚点（字幕里出现过的数字、≥3 字母的外文词）至少一半要落在所引时间前 2 分钟到后 6 分钟的字幕里。"""
    starts = sorted({int(t) for t, _ in lines})
    bad, misplaced, unverifiable, checked = [], [], 0, 0
    if not starts:
        return [], {"cite_bad": 0, "misplaced": 0, "unverifiable": 0}
    body = body_of(note)
    for m in TS.finditer(body):
        sec = to_sec(m[1])
        near = min(starts, key=lambda x: abs(x - sec))
        if abs(near - sec) > 5:  # 差 1–2 秒（如 08:49 vs 08:51）不影响跳转，不报
            bad.append((f"[{m[1]}]", f"字幕里没有这个起始时间，最近的是 [{hms(near)}]"))
    ref_nums = num_values(tr)
    ref_words = {w.lower() for w in re.findall(CAMEL, deaccent(tr))}
    for blk in kp_blocks(body):
        m = TS.search(blk[0]) or TS.search("\n".join(blk))
        if not m:
            continue
        t = to_sec(m[1])
        text = TS.sub("", "\n".join(blk))
        text = re.sub(r"\]\([^)]*\)|https?://\S+", "", text)
        anchors = [("n", v) for v in num_values(text) if v >= 10 and v in ref_nums]
        anchors += [("w", w) for w in {w.lower() for w in re.findall(CAMEL, deaccent(text))}
                    if len(w) >= 3 and w in ref_words and w not in COMMON]
        if len(anchors) < 2:
            unverifiable += 1
            continue
        checked += 1
        # 知识点常引「话题开始」的时间，依据/例子在其后几分钟才出现：窗口取前 2 分钟到后 6 分钟
        win = " ".join(y for x, y in lines if t - 120 <= x <= t + 360)
        wn, ww = num_values(win), {w.lower() for w in re.findall(CAMEL, deaccent(win))}
        hit = sum(1 for k, v in anchors if (v in wn if k == "n" else v in ww))
        if hit * 2 < len(anchors):
            title = re.sub(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", r"\1", re.findall(r"\*\*(.+?)\*\*", blk[0])[0])
            misplaced.append((f"[{m[1]}]", f"知识点「{title[:20]}」的数字/外文词只有 {hit}/{len(anchors)} 个在该时间前 2 分钟到后 6 分钟内，时间戳可能错位"))
    return bad + misplaced, {"cite_bad": len(bad), "misplaced": len(misplaced), "unverifiable": unverifiable,
                             "anchored": checked}


def lint(note, W=None):
    body = body_of(note)
    issues, stats = [], {}
    supp = body.count("补充")
    stats["supplement"] = supp
    if supp > LIMITS["SUPP_MAX"]:
        issues.append(f"「补充」出现 {supp} 次，上限 {LIMITS['SUPP_MAX']}：『适用条件与局限』本身就是分析栏，"
                      f"删掉这一栏里的「（补充）」前缀；只在引入视频以外的资料/事实核对时保留。")
    sents = sentences(body)
    grams = [bigrams(s) for s in sents]
    dups = []
    for i in range(len(sents)):
        for j in range(i + 1, len(sents)):
            a, b = grams[i], grams[j]
            if a and b and len(a & b) / len(a | b) >= LIMITS["DUP_SIM"]:
                dups.append((sents[i][:40], sents[j][:40]))
    stats["near_dup_pairs"] = len(dups)
    if len(dups) > LIMITS["DUP_MAX"]:
        issues.append(f"近似重复句 {len(dups)} 对（上限 {LIMITS['DUP_MAX']}），合并或删除后者：" +
                      "；".join(f"「{a}…」≈「{b}…」" for a, b in dups[:8]))
    over = []
    for sec in re.split(r"^### ", body, flags=re.M)[1:]:
        name = sec.splitlines()[0].strip()
        for kind in ("warning", "example"):
            n = len(re.findall(rf"^>\s*\[!{kind}\]", sec, re.M))
            if n > LIMITS["CALLOUT_PER_SECTION"]:
                over.append(f"「{name}」有 {n} 个 [!{kind}]")
    stats["callout_over"] = len(over)
    if over:
        issues.append("每个小节 warning/example 各最多 1 个，多的合并：" + "；".join(over))
    phr = {p: body.count(p) for p in BOILER if body.count(p) > LIMITS["PHRASE_MAX"]}
    stats["boilerplate"] = sum(body.count(p) for p in BOILER)
    if phr:
        issues.append("套话重复：" + "、".join(f"「{p}」{n} 次" for p, n in phr.items()) +
                      f"（每个最多 {LIMITS['PHRASE_MAX']} 次）。同一判断在全文说一次即可，可集中写进 [!warning] 或方法步骤。")
    long_lines = [l.strip()[:30] for l in body.splitlines()
                  if l.lstrip().startswith("-") and len(TS.sub("", l).strip()) > LIMITS["LINE_MAX"]]
    stats["long_lines"] = len(long_lines)  # 只统计：长句常是信息密度高（Opus 基准也有 9 条），不判超标
    stats["body_chars"] = len(re.sub(r"\s", "", body))
    stats["timestamps"] = sorted({m[1] for m in TS.finditer(body)})
    stats["knowledge_points"] = len(re.findall(r"^- \*\*", body, re.M))
    stats["over_n"] = len(issues)
    # 严重度（修订守卫用）：超出量而不是条数
    stats["over_score"] = round(max(0, supp - LIMITS["SUPP_MAX"]) / 5 + max(0, len(dups) - LIMITS["DUP_MAX"]) + len(over)
                                + sum(n - LIMITS["PHRASE_MAX"] for n in phr.values()), 2)
    stats["links"] = len(links(note))
    stats["under_n"] = stats["ground_n"] = stats["under_score"] = 0
    stats["gaps"], stats["ground"] = [], []
    if W:
        tr, lines, dur = load_work(W)
        u, gaps, ust = under(note, tr, lines, dur)
        issues += u
        stats["under_n"], stats["gaps"] = len(u), gaps
        stats["under_score"] = len(ust["thin"]) + len(ust["big_gaps"]) + ust["kp_short"] + ust["kp_shallow"]
        stats["need_chars"] = ust["need_chars"]
        stats["coverage"] = f"{ust['windows'] - len(ust['thin'])}/{ust['windows']}"
        try:
            ctx = json.load(open(os.path.join(W, "ctx.json"), encoding="utf-8"))
        except (OSError, ValueError):
            ctx = {}
        c, cst = cites(note, tr, lines)
        stats.update(cst)
        if c:
            issues.append("引用时间戳有问题——只用字幕行首出现过的时间，并引用论点真正出现的位置：" +
                          "；".join(f"{x} {why}" for x, why in c[:15]))
        g = ground(note, tr, ctx) + c  # 时间戳问题并入事实类，参与修订与守卫
        if g:
            gw = [(x, ln) for x, ln in g if (x, ln) not in c]
            if gw:
                issues.append("字幕里找不到这些数字/外文词/人名，且所在行没标「补充」或「待核实」——核对字幕改正，"
                              "或在该行注明「待核实」/「（补充）」：" + "；".join(f"「{x}」（{ln}）" for x, ln in gw[:15]))
        stats["ground_n"], stats["ground"] = len(g), g
    return issues, stats


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--json"]
    if not args:
        print(__doc__); sys.exit(2)
    issues, stats = lint(open(args[0], encoding="utf-8").read(), args[1] if len(args) > 1 else None)
    if "--json" in sys.argv:
        print(json.dumps({"issues": issues, "stats": {k: v for k, v in stats.items() if k not in ("timestamps", "gaps")}},
                         ensure_ascii=False, indent=1))
    else:
        for i in issues:
            print("-", i)
    sys.exit(1 if issues else 0)  # exit: 0,1
