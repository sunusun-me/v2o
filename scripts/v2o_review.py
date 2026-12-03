#!/usr/bin/env python3
"""v2o review：把 v2o 交给 Arena（arena.ai）上的两个匿名前沿模型盲评——准备材料、存档评审、转成工单（只在你运行时执行，不常驻）

对战和投票必须你本人在 Arena 网页上做：排行榜靠真人匿名投票，脚本代投会污染它。这里只自动化前后两头。

用法:
  v2o review pack  [--extra 路径,…] [--max-chars N] [--no-clip]
      拼好「评审提示词 + README + SKILL.md + 核心脚本」，脱敏（本机路径→~/，密钥/cookie→[已脱敏]），
      超长按文件截断，复制到剪贴板，同时存一份到 $V2O_CACHE/review/。到 Arena 的 Battle 里粘贴即可。
  v2o review save  [--a 文件 --b 文件] [--model-a 名 --model-b 名] [--vote A|B|tie|bad]
      投完票、模型名揭晓之后运行。默认：在对战页 Cmd+A、Cmd+C 复制整页 → 回车，自动切出 A/B 两份评审和模型名
      （去掉推理模型的思考过程），你只需选投票；认不出整页时退回分别粘贴。--page 文件 / --a --b 文件 用于脚本调用。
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
        # 每行前加「行号| 」：模型不用自己数行，引用的 文件:行号 才可能准（2026-12-03 第 4 轮行号普遍偏 50 行）
        w = len(str(body.count("\n") + 1))
        body = "\n".join(f"{i:>{w}}| {line}" for i, line in enumerate(body.splitlines(), 1))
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
    for path, a, b in re.findall(r"([A-Za-z0-9_./-]+\.(?:py|md|sh|tsv|json))[:：]\s*(\d+)(?:\s*[-–]\s*(\d+))?", text):
        if (path, a, b) in seen:
            continue
        seen.add((path, a, b))
        f = _find(path)
        if f is None:
            bad.append(f"{path}:{a}（文件不存在）"); continue
        lines = _rd(f).splitlines(); n = len(lines)
        if int(b or a) > n or int(a) < 1:
            bad.append(f"{path}:{a}{'-' + b if b else ''}（文件只有 {n} 行）"); continue
        if not b and not lines[int(a) - 1].strip():
            bad.append(f"{path}:{a}（指向空行，行号多半不准）"); continue
        ok += 1
    for path, names in re.findall(r"([A-Za-z0-9_./-]+\.py)(?:::|[:：]|\s*的\s*)\s*`?((?:[A-Za-z_]\w*(?:\(\))?\s*/\s*)*[A-Za-z_]\w*(?:\(\))?)", text):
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


HEADINGS = ("总评", "评分", "最值得改的 5 件事", "最值得改的5件事", "应该保留的设计", "需要作者确认")
MODEL_LINE = re.compile(r"^[a-z0-9][a-z0-9._:/-]{1,62}[a-z0-9]$")
NOT_MODEL = {"try", "else", "finally", "return", "pass", "true", "false", "none", "null", "main", "done"}


def _page_md(lines):
    """Arena 整页复制出来的纯文本 → 还原成 markdown：小标题加 ##，Tab 表格转 | 表，「最值得改」逐行编号"""
    out, sec, n, item_open = [], "", 0, False
    # 「最值得改」里有「改动量」行 → 一条建议是多行（标题…改动量）；没有 → 一行一条
    grouped = any(re.match(r"^(预计)?改动量", x.strip()) for x in lines)
    for l in lines:
        t = l.strip()
        h = t.lstrip("#").strip()
        if h in HEADINGS:
            sec, n, item_open = h, 0, False
            out += ["", f"## {h}"]; continue
        if "\t" in l and sec == "评分":
            cells = [c.strip() for c in l.split("\t")]
            out.append("| " + " | ".join(cells) + " |")
            if cells[0] == "维度":
                out.append("|" + "---|" * len(cells))
            continue
        if sec.startswith("最值得改") and t and not re.match(r"^\d+[.、)）]", t):
            if item_open:
                out.append(f"   {t}")
            else:
                n += 1; out.append(f"{n}. {t}"); item_open = grouped
            if re.match(r"^(预计)?改动量", t):
                item_open = False
            continue
        if sec in ("应该保留的设计", "需要作者确认") and t and not t.startswith(("-", "*")):
            out.append(f"- {t}"); continue
        out.append(l.rstrip())
    return "\n".join(out).strip() + "\n"


def _is_head(line, *names):
    return line.strip().lstrip("#").strip() in names


def parse_page(text):
    """从 Arena 对战页整页文本里切出两份回答：返回 [(模型名, 评审 markdown, 说明)]；认不出返回 []。
    按结构切，不靠模型名长相（2026-12-03 第 4 轮模型名带大写/空格，旧规则扫进了代码）：
      题目首行 → 下一个非空行 = 模型 A 名 → 回答 A（含「总评」）→ 一个短行 = 模型 B 名，其后几行内出现
      「Thought for」或「总评」→ 回答 B → 题目全文再次出现 / 页脚。
    推理模型的回答前有「Thought for N seconds」+ 思考过程，正式回答从最后一个「总评」开始。"""
    prompt_head = _rd(PROMPT).strip().splitlines()[0][:30] if os.path.exists(PROMPT) else "你是一位资深的软件工程评审"
    L = text.replace("\r", "").splitlines()
    nxt = lambda i: next((k for k in range(i + 1, len(L)) if L[k].strip()), None)
    def starts_resp(k):  # 模型名的下一个非空行，必须就是「Thought for …」或「总评」
        j = nxt(k)
        return j is not None and (re.match(r"^Thought for ", L[j].strip()) is not None or _is_head(L[j], "总评"))
    for st, line in enumerate(L):
        if not line.strip().startswith(prompt_head):
            continue
        a = nxt(st)
        if a is None or len(L[a].strip()) > 64 or not starts_resp(a):
            continue  # 侧栏里的会话标题等：后面不是「模型名 + 回答」
        heads = [k for k in range(a + 1, len(L)) if _is_head(L[k], "总评")]
        if not heads:
            continue
        b = next((k for k in range(heads[0] + 1, len(L))
                  if L[k].strip() and len(L[k].strip()) <= 64 and not L[k].strip().startswith(prompt_head)
                  and not _is_head(L[k], *HEADINGS) and L[k - 1].strip() == "" and starts_resp(k)), None)
        if b is None:
            continue
        end = next((k for k in range(b + 1, len(L)) if L[k].strip().startswith(prompt_head)
                    or L[k].strip() in ("Chat", "Powered by SupaMaus")), len(L))
        out = []
        for x, y in ((a, b), (b, end)):
            block = L[x + 1:y]
            note = ""
            if any(re.match(r"^Thought for ", t.strip()) for t in block):
                hs = [k for k, t in enumerate(block) if _is_head(t, "总评")]
                if hs:
                    note = "已去掉思考过程"
                    block = block[hs[-1]:]
            out.append((L[x].strip(), _page_md(block), note))
        looks = all(re.search(r"^## (总评|评分)", md, re.M) for _, md, _ in out)
        if looks and out[0][0] != out[1][0]:
            return out
    return []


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
    page = None
    if a.page:
        page = parse_page(_rd(a.page))
        if not page:
            sys.exit("v2o review: --page 里认不出对战结构（题目 + 两个模型名）")
    elif not (a.a or a.b):
        raw = read_block("对战整页（在 Arena 揭晓模型名后 Cmd+A、Cmd+C）")
        page = parse_page(raw) or None
        if not page:
            d0 = os.path.expanduser(os.environ.get("V2O_REVIEW_DIR") or os.path.join(CACHE, "reviews"))
            os.makedirs(d0, exist_ok=True)
            fail = os.path.join(d0, f"_arena-page-fail-{datetime.datetime.now():%Y%m%d-%H%M%S}.txt")
            _wr(fail, raw)
            print(f"认不出整页对战结构，原文已存 {fail}（发给 Claude 修解析）；改为分别粘贴两份")
    if page:
        (ma0, A, na), (mb0, B, nb) = page
        a.model_a, a.model_b = a.model_a or ma0, a.model_b or mb0
        print(f"  A = {ma0}（{len(A.splitlines())} 行{'，' + na if na else ''}）")
        print(f"  B = {mb0}（{len(B.splitlines())} 行{'，' + nb if nb else ''}）")
    else:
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
            m = r[f"model_{side}"]; s = st.setdefault(m, {"n": 0, "win": 0, "sugg": 0, "score": [], "ev": [0, 0], "cw": 0, "cn": 0})
            if r.get("claude_pick"):
                s["cn"] += 1; s["cw"] += r["claude_pick"] == side.upper()
            ev = r.get(f"evidence_{side}") or [0, 0]; s["ev"][0] += ev[0]; s["ev"][1] += ev[1]
            s["n"] += 1; s["sugg"] += r.get(f"n_sugg_{side}", 0)
            s["win"] += r["vote"] == side.upper()
            if r.get(f"avg_{side}") is not None: s["score"].append(r[f"avg_{side}"])
    print(f"{'模型':36s} 参评 胜 胜率  平均建议  平均给分  证据有效  核实后胜")
    for m, s in sorted(st.items(), key=lambda kv: (-kv[1]["win"] / kv[1]["n"], -kv[1]["n"])):
        sc = f"{sum(s['score']) / len(s['score']):.2f}" if s["score"] else "-"
        evp = f"{s['ev'][0] / s['ev'][1]:.0%}" if s["ev"][1] else "-"
        cw = f"{s['cw']}/{s['cn']}" if s["cn"] else "-"
        print(f"{m[:36]:36s} {s['n']:4d} {s['win']:2d} {s['win'] / s['n']:4.0%}  {s['sugg'] / s['n']:8.1f}  {sc:>7s}  {evp:>7s}  {cw:>7s}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v2o review", description="Arena 半自动盲评：pack / save / stats")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack"); p.add_argument("--extra"); p.add_argument("--max-chars", type=int, default=MAX_CHARS)
    p.add_argument("--no-clip", action="store_true")
    s = sub.add_parser("save")
    for k in ("--a", "--b", "--model-a", "--model-b", "--vote", "--date", "--page"):
        s.add_argument(k)
    sub.add_parser("stats")
    a = ap.parse_args(argv)
    return {"pack": cmd_pack, "save": cmd_save, "stats": cmd_stats}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())  # exit: 0,1,2
