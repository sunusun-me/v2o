#!/usr/bin/env python3
"""v2o review：把 v2o 交给 Arena（arena.ai）上的两个匿名前沿模型盲评——准备材料、存档评审、转成工单（只在你运行时执行，不常驻）

对战和投票必须你本人在 Arena 网页上做：排行榜靠真人匿名投票，脚本代投会污染它。这里只自动化前后两头。

用法:
  v2o review pack  [--extra 路径,…] [--max-chars N] [--no-clip]
      拼好「评审提示词 + README + SKILL.md + 核心脚本」，脱敏（本机路径→~/，密钥/cookie→[已脱敏]），
      超长按文件截断，复制到剪贴板，同时存一份到 $V2O_CACHE/review/。到 Arena 的 Battle 里粘贴即可。
  v2o review save  [--a 文件 --b 文件] [--model-a 名 --model-b 名] [--vote A|B|tie|bad]
      投完票、模型名揭晓之后运行。不给 --a/--b 就依次要 A、B 两份评审：直接粘贴进终端（自动收完），或复制后按回车读剪贴板。
      存成 <评审目录>/v2o-arena-日期.md，追加一行台账 reviews.jsonl；设置了 V2O_REVIEW_INBOX 时，
      把胜方（平局则双方）的「最值得改的 5 件事」写成一张给 Kerr 的工单卡放进那个目录。
  v2o review stats
      台账统计：每个模型参评几次、赢几次、平均给几条建议、平均打分——前沿模型「代码评审能力」的外部参照。

环境变量:
  V2O_REVIEW_DIR    评审存档目录（默认 $V2O_CACHE/reviews）
  V2O_REVIEW_INBOX  工单卡目录（如 agent-vault/inbox/todo；不设就不生成卡）
  V2O_REVIEW_CARD_TO 工单卡接收人（默认 Kerr）
"""
import argparse, datetime, glob, importlib.util, json, os, re, shutil, subprocess, sys

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))
PROMPT = os.path.join(SKILL, "references", "review-prompt.md")
FILES = ["README.md", "SKILL.md", "scripts/v2o_run.py", "scripts/v2o_llm.py", "scripts/v2o_publish.py"]
MAX_CHARS = 100_000


def _rd(p):
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()


def _wr(p, text):
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def _scan_patterns():
    """复用 v2o_publish 的敏感信息规则（同一处定义），加载失败就用最小集合兜底"""
    try:
        spec = importlib.util.spec_from_file_location("v2o_publish", os.path.join(SKILL, "scripts", "v2o_publish.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return list(m._P)
    except Exception:
        return ["/" + "Users/[^/\\s]+/", "s" + "k-[\\w-]{16,}"]


_PAT = _scan_patterns()
_HOME = re.compile("|".join(p for p in _PAT if "Users/" in p or "home/" in p))
_SECRET = re.compile("|".join(p for p in _PAT if "Users/" not in p and "home/" not in p), re.I | re.M)


def redact(text):
    """本机路径换成 ~/，其余命中（密钥、cookie、私钥…）换成 [已脱敏]。返回 (文本, 命中数)"""
    text, n1 = _HOME.subn("~/", text)
    text, n2 = _SECRET.subn("[已脱敏]", text)
    return text, n1 + n2


def clip_copy(text):
    for cmd in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, input=text, text=True, check=False)
            return True
    return False


def clip_paste():
    for cmd in (["pbpaste"], ["wl-paste"], ["xclip", "-selection", "clipboard", "-o"]):
        if shutil.which(cmd[0]):
            return subprocess.run(cmd, capture_output=True, text=True).stdout
    sys.exit("v2o review: 找不到读取剪贴板的命令（pbpaste）；改用 --a/--b 传文件")


def build_pack(files, max_chars):
    """返回 (材料全文, [(路径, 原长, 实际长, 脱敏数)])"""
    head = _rd(PROMPT).strip()
    parts, rows = [head, "\n\n---\n\n# 材料"], []
    budget = max_chars - len(head) - 200
    for rel in files:
        p = os.path.join(SKILL, rel)
        if not os.path.isfile(p):
            rows.append((rel, 0, 0, 0)); continue
        raw = _rd(p)
        body, hits = redact(raw)
        room = max(0, budget - len(rel) - 40)
        if len(body) > room:
            body = body[:room] + f"\n…（已截断：原文 {len(raw)} 字符，只附前 {room} 字符）"
        lang = "python" if rel.endswith(".py") else "markdown"
        block = f"\n\n## 文件：{rel}\n\n```{lang}\n{body}\n```"
        budget -= len(block)
        parts.append(block)
        rows.append((rel, len(raw), len(body), hits))
        if budget <= 0:
            break
    return "".join(parts), rows


def cmd_pack(a):
    files = FILES + [x.strip() for x in (a.extra or "").split(",") if x.strip()]
    text, rows = build_pack(files, a.max_chars)
    out = os.path.join(CACHE, "review"); os.makedirs(out, exist_ok=True)
    path = os.path.join(out, f"pack-{datetime.datetime.now():%Y%m%d-%H%M}.md")
    _wr(path, text)
    for rel, raw, used, hits in rows:
        note = "缺失" if raw == 0 else ("截断" if used < raw else "完整")
        print(f"  {rel:28s} {raw:7d} 字符 → {used:7d}  {note}" + (f"，脱敏 {hits} 处" if hits else ""))
    print(f"合计 {len(text)} 字符（上限 {a.max_chars}）；已存 {path}")
    if not a.no_clip and clip_copy(text):
        print("已复制到剪贴板 → 打开 https://arena.ai 选 Battle，粘贴发送；读完两边投票，揭晓模型名后运行 v2o review save")
    return 0


# ---------- 解析评审 ----------
def section(text, key):
    """取「## …key…」小标题下的正文，到下一个 ## 为止"""
    m = re.search(rf"^#+[^\n]*{key}[^\n]*\n(.*?)(?=^#+ |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def scores(text):
    """评分表里每行最后能读到的 1–5 分；读不到返回空"""
    out = []
    for line in section(text, "评分").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and re.fullmatch(r"[1-5](\.\d)?", cells[1]):
            out.append(float(cells[1]))
    return out


def suggestions(text):
    """「最值得改」小节里按编号拆开的条目"""
    body = section(text, "最值得改")
    items = re.split(r"(?m)^\s*(?:\*\*)?\d+[.、)）](?:\*\*)?\s*", body)
    items = items[1:] if len(items) > 1 else []  # 第一段是编号前的引言，不算建议
    return [i.strip() for i in items if i.strip()][:10]


def _find(path):
    cand = [os.path.join(SKILL, path.lstrip("./"))] + glob.glob(os.path.join(SKILL, "**", os.path.basename(path)), recursive=True)
    return next((c for c in cand if os.path.isfile(c)), None)


def evidence(text):
    """核对评审里的代码引用：「路径:行号[-行号]」要求文件存在、行号在范围内；
    「路径:函数名()」（可用 / 连写多个）要求文件里真有 def 函数名 或 名字 = 。返回 (有效数, 总数, [无效引用])"""
    ok, bad, seen = 0, [], set()
    for path, a, b in re.findall(r"([\w./-]+\.(?:py|md|sh|tsv|json))[:：]\s*(\d+)(?:\s*[-–]\s*(\d+))?", text):
        if (path, a, b) in seen:
            continue
        seen.add((path, a, b))
        f = _find(path)
        if f is None:
            bad.append(f"{path}:{a}（文件不存在）"); continue
        n = len(_rd(f).splitlines())
        if int(b or a) > n or int(a) < 1:
            bad.append(f"{path}:{a}{'-' + b if b else ''}（文件只有 {n} 行）"); continue
        ok += 1
    for path, names in re.findall(r"([\w./-]+\.py)[:：]\s*((?:[A-Za-z_]\w*(?:\(\))?\s*/\s*)*[A-Za-z_]\w*(?:\(\))?)", text):
        f = _find(path)
        for name in re.findall(r"[A-Za-z_]\w*", names):
            if (path, name) in seen:
                continue
            seen.add((path, name))
            if f is None:
                bad.append(f"{path}:{name}（文件不存在）"); continue
            if re.search(rf"^\s*(?:async\s+)?def\s+{name}\b|^{name}\s*=|^\s*(?:from\s+\S+\s+)?import\b[^\n]*\b{name}\b", _rd(f), re.M):
                ok += 1
            else:
                bad.append(f"{path}:{name}（文件里没有这个函数/常量）")
    return ok, len(seen), bad


def ask(prompt, choices=None):
    while True:
        v = input(prompt).strip()
        if not choices or v.upper() in choices or v.lower() in choices:
            return v
        print(f"  请输入 {'/'.join(choices)}")


def git_rev():
    try:
        return subprocess.run(["git", "-C", SKILL, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""


def read_block(label, stream=None, wait=0.8):
    """读一份评审：直接粘贴多行进来（粘贴结束后 0.8 秒内没有新内容就算收完，不用按 Ctrl-D），
    或者先在网页上复制、这里直接回车，从剪贴板读。直接读文件描述符，避开 Python 输入缓冲吞掉后续行。"""
    import select
    stream = stream or sys.stdin
    print(f"{label}：把评审全文粘贴到这里（贴完稍等一下自动收完）；或者先在网页上复制，再直接按回车读剪贴板", flush=True)
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        fd = None
    if fd is None:  # 测试里的 StringIO 之类：第一行空 → 剪贴板，否则读到底
        first = stream.readline()
        return clip_paste() if first.strip() == "" else first + stream.read()
    chunks = [os.read(fd, 65536)]
    if chunks[0].strip() == b"":
        return clip_paste()
    while select.select([fd], [], [], wait)[0]:
        b = os.read(fd, 65536)
        if not b:
            break
        chunks.append(b)
    text = b"".join(chunks).decode("utf-8", errors="replace")
    print(f"  收到 {len(text.splitlines())} 行、{len(text)} 字符", flush=True)
    return text


def cmd_save(a):
    A = _rd(a.a) if a.a else read_block("模型 A 的评审")
    B = _rd(a.b) if a.b else read_block("模型 B 的评审")
    if A.strip() == B.strip():
        sys.exit("v2o review: A 和 B 的内容一样（是不是忘了复制第二份？）")
    ma = a.model_a or ask("模型 A 是（揭晓后的名字）：")
    mb = a.model_b or ask("模型 B 是：")
    vote = (a.vote or ask("你投了哪边 A / B / tie（平局）/ bad（都不好）：", {"A", "B", "TIE", "BAD"})).upper()
    if vote not in {"A", "B", "TIE", "BAD"}:
        sys.exit("v2o review: --vote 只能是 A / B / tie / bad")
    d = os.path.expanduser(os.environ.get("V2O_REVIEW_DIR") or os.path.join(CACHE, "reviews"))
    os.makedirs(d, exist_ok=True)
    day = a.date or f"{datetime.date.today():%Y-%m-%d}"
    path, n = os.path.join(d, f"v2o-arena-{day}.md"), 2
    while os.path.exists(path):
        path = os.path.join(d, f"v2o-arena-{day}-{n}.md"); n += 1
    rev = git_rev()
    sa, sb, ga, gb = scores(A), scores(B), suggestions(A), suggestions(B)
    winner = {"A": ma, "B": mb}.get(vote, "")
    avg = lambda s: round(sum(s) / len(s), 2) if s else None
    ea, eb = evidence(A), evidence(B)
    pct = lambda e: f"{e[0]}/{e[1]}" + (f"（{e[0] / e[1]:.0%}）" if e[1] else "")
    bad_lines = "".join(f"- A：{x}\n" for x in ea[2][:15]) + "".join(f"- B：{x}\n" for x in eb[2][:15])
    verify = (f"## 证据核验（脚本自动）\n\n引用的「文件:行号」能在 v2o {rev or '当前版本'} 里找到：A {pct(ea)}，B {pct(eb)}。\n"
              f"只核对文件存在、行号在范围内，不核对那一行说的是不是评审所说的内容（那是下面判读的事）。\n\n"
              + (f"无效引用：\n{bad_lines}\n" if bad_lines else "没有无效引用。\n\n")
              + "## Claude 判读\n\n（待写：把这个文件的路径发给 Claude）\n\n")
    _wr(path, 
        f"---\ntype: v2o-review\ndate: {day}\nv2o_rev: {rev}\nmodel_a: {ma}\nmodel_b: {mb}\nvote: {vote}\nwinner: {winner}\n---\n\n"
        f"# v2o Arena 盲评 {day}\n\n| | 模型 | 平均分 | 建议条数 |\n|---|---|---|---|\n"
        f"| A{' ✅' if vote == 'A' else ''} | {ma} | {avg(sa)} | {len(ga)} |\n| B{' ✅' if vote == 'B' else ''} | {mb} | {avg(sb)} | {len(gb)} |\n\n"
        f"投票：{vote}（v2o 版本 {rev or '未知'}）\n\n{verify}## 评审 A · {ma}\n\n{A.strip()}\n\n## 评审 B · {mb}\n\n{B.strip()}\n")
    led = os.path.join(d, "reviews.jsonl")
    with open(led, "a", encoding="utf-8") as f:
        f.write(json.dumps({"date": day, "file": os.path.basename(path), "v2o_rev": rev, "model_a": ma, "model_b": mb,
                            "vote": vote, "winner": winner, "avg_a": avg(sa), "avg_b": avg(sb),
                            "n_sugg_a": len(ga), "n_sugg_b": len(gb),
                            "evidence_a": list(ea[:2]), "evidence_b": list(eb[:2])}, ensure_ascii=False) + "\n")
    print(f"证据核验：A {pct(ea)}，B {pct(eb)}" + ("（有无效引用，见存档）" if ea[2] or eb[2] else ""))
    print(f"已存 {path}；台账 {led}")
    print("要 Claude 判读：把上面这个存档路径发给它，它会写进「Claude 判读」一节，并附一段可贴回 Arena 的英文反馈")
    card = make_card(path, day, vote, ma, mb, ga, gb)
    if card:
        print(f"已生成工单卡 {card}")
    elif vote != "BAD" and not (ga or gb):
        print("没读到「最值得改的 5 件事」小节（模型没按格式写？），未生成工单卡；可手工从存档里挑")
    return 0


def make_card(path, day, vote, ma, mb, ga, gb):
    inbox = os.environ.get("V2O_REVIEW_INBOX")
    if not inbox or vote == "BAD":
        return None
    picks = {"A": [(ma, ga)], "B": [(mb, gb)]}.get(vote, [(ma, ga), (mb, gb)])
    picks = [(m, g) for m, g in picks if g]
    if not picks:
        return None
    inbox = os.path.expanduser(inbox); os.makedirs(inbox, exist_ok=True)
    stamp = datetime.datetime.now()
    card_id = f"R{stamp:%m%d%H%M}"
    f = os.path.join(inbox, f"{stamp:%Y%m%d-%H%M}-{card_id}.md")
    body = "\n\n".join(f"### 来自 {m}\n\n" + "\n\n".join(f"{i}. {s}" for i, s in enumerate(g, 1)) for m, g in picks)
    _wr(f, 
        f"---\ncard: {card_id}\ntitle: v2o 外部评审建议（Arena {day}）\nto: {os.environ.get('V2O_REVIEW_CARD_TO', 'Kerr')}\n"
        f"from: v2o-review\nstatus: new\nplaybook: plan\n"
        f"done: 拆成 1–3 张施工小卡并派出（每张带可执行的完成谓词，v2o 全部测试通过）；不采纳的条目写明理由\n"
        f"tier: free\nsource: {path}\n---\n# v2o 外部评审建议（{day}）\n\n"
        f"评审原文：{path}\n\n先核实每条建议的证据（文件:行号）是否属实；按收益 ÷ 成本挑选，别全做。\n\n{body}\n")
    return f


def cmd_stats(a):
    d = os.path.expanduser(os.environ.get("V2O_REVIEW_DIR") or os.path.join(CACHE, "reviews"))
    led = os.path.join(d, "reviews.jsonl")
    if not os.path.exists(led):
        print(f"还没有评审台账（{led}）"); return 0
    st = {}
    for line in _rd(led).splitlines():
        r = json.loads(line)
        for side in ("a", "b"):
            m = r[f"model_{side}"]; s = st.setdefault(m, {"n": 0, "win": 0, "sugg": 0, "score": [], "ev": [0, 0]})
            ev = r.get(f"evidence_{side}") or [0, 0]; s["ev"][0] += ev[0]; s["ev"][1] += ev[1]
            s["n"] += 1; s["sugg"] += r.get(f"n_sugg_{side}", 0)
            s["win"] += r["vote"] == side.upper()
            if r.get(f"avg_{side}") is not None: s["score"].append(r[f"avg_{side}"])
    print(f"{'模型':36s} 参评 胜 胜率  平均建议  平均给分  证据有效")
    for m, s in sorted(st.items(), key=lambda kv: (-kv[1]["win"] / kv[1]["n"], -kv[1]["n"])):
        sc = f"{sum(s['score']) / len(s['score']):.2f}" if s["score"] else "-"
        evp = f"{s['ev'][0] / s['ev'][1]:.0%}" if s["ev"][1] else "-"
        print(f"{m[:36]:36s} {s['n']:4d} {s['win']:2d} {s['win'] / s['n']:4.0%}  {s['sugg'] / s['n']:8.1f}  {sc:>7s}  {evp:>7s}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v2o review", description="Arena 半自动盲评：pack / save / stats")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack"); p.add_argument("--extra"); p.add_argument("--max-chars", type=int, default=MAX_CHARS)
    p.add_argument("--no-clip", action="store_true")
    s = sub.add_parser("save")
    for k in ("--a", "--b", "--model-a", "--model-b", "--vote", "--date"):
        s.add_argument(k)
    sub.add_parser("stats")
    a = ap.parse_args(argv)
    return {"pack": cmd_pack, "save": cmd_save, "stats": cmd_stats}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())  # exit: 0,1,2
