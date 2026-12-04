#!/usr/bin/env python3
"""v2o 第 5-6 步（确定性）：校验模型产出 → 生成 Canvas → 安全写入 vault

用法: v2o_finalize.py <工作目录> [--dry-run]
读取: <工作目录>/ctx.json, note.md, canvas_spec.json
写入: $VAULT/<YYYY-MM-DD 中文标题>.md 和同名 .canvas（同名已存在则加 (2)，永不覆盖）
退出码: 0 成功（stdout 打印 JSON 结果） / 1 校验失败（stderr 列出全部问题，vault 不做任何改动）
        5 与已有笔记重复（不写入，设 V2O_FORCE=1 可强制另存）
"""
import json, math, os, re, sys, unicodedata, uuid

from v2o_dedupe import find_duplicate

VAULT = os.path.expanduser(os.environ.get("V2O_VAULT", "~/Documents/Obsidian"))
BAD = r'[\\/:*?"<>|#^\[\]]'


def die(errs, warns):
    for w in warns:
        print("⚠️ ", w, file=sys.stderr)
    for e in errs:
        print("❌", e, file=sys.stderr)
    print(f"\n校验失败：{len(errs)} 个错误。按上面逐条修正产出文件后重跑。vault 未改动。", file=sys.stderr)
    sys.exit(1)


def _link_key(s):
    """双链比对用的宽松键：忽略大小写、空白、全/半角标点差异。"""
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub(r"[\s\-_—–·・:：,，.。'\"“”‘’()（）\[\]【】]", "", s)


class Names(list):
    """vault 笔记名（排好序的 list，兼容旧用法）+ .aliases {别名: 笔记名}。"""
    aliases = {}


def vault_note_names(vault=None):
    """C4：与 hy4 卡片、Claude 兜底同一个扫描口径（v2o_vindex.scan）。→ Names"""
    import v2o_vindex
    idx = v2o_vindex.scan(vault or VAULT)
    out = Names(sorted(e["name"] for e in idx))
    out.aliases = v2o_vindex.alias_map(idx)
    return out


def unmatched_mode():
    """未命中 vault 的 [[x]] 怎么办：keep（默认，概念节点，R12031127）| plain（降成纯文本）。V2O_LINK_UNMATCHED 控制。"""
    return "plain" if os.environ.get("V2O_LINK_UNMATCHED", "").strip().lower() == "plain" else "keep"


def align_links(note, names, aliases=None, unmatched=None, keep=()):
    """把写法稍有出入的 [[x]] 对上 vault 里已有笔记的确切文件名（大小写、空格、全半角标点）。
    两条引擎都经过 finalize，所以在这里统一做（R12031127 第 2 条）。
    C4：命中 frontmatter 别名的也对齐成 [[笔记名|原文]]（aliases 缺省时取 names.aliases）。
    对不上的默认保持原样：Obsidian 里未建笔记的 [[概念]] 本身就是知识图谱的概念节点，不降级；
    unmatched="plain"（或 V2O_LINK_UNMATCHED=plain）时降成纯文本，keep 里的名字（本篇、同批互链笔记）除外。
    → (新笔记, 改写数)"""
    aliases = getattr(names, "aliases", {}) if aliases is None else aliases
    unmatched = unmatched or unmatched_mode()
    exact = set(names)
    loose = {}
    for n in names:
        loose.setdefault(_link_key(n), n)
    for a, n in aliases.items():
        loose.setdefault(_link_key(a), n)
    keep_keys = {_link_key(k) for k in keep}
    fixed = 0

    def sub(m):
        nonlocal fixed
        target, rest = m[1], m[2] or ""
        if target in exact:
            return m[0]
        hit = loose.get(_link_key(target))
        if not hit:
            if unmatched != "plain" or _link_key(target) in keep_keys:
                return m[0]
            fixed += 1
            shown = rest.split("|", 1)[1].strip() if "|" in rest else ""
            return shown or target.strip()
        fixed += 1
        return f"[[{hit}{rest}]]" if rest else f"[[{hit}|{target}]]"
    return re.sub(r"\[\[([^\]|#]+?)((?:[#|][^\]]*)?)\]\]", sub, note), fixed


# 可执行内容白名单（确定性，不靠提示词）：Obsidian 里会被执行或加载外部内容的写法一律拒收。
# 普通代码块、行内代码里的同样字样只是文本，不拦（仓库笔记常引用 HTML/JS 代码）。
EXEC_FENCE = re.compile(r"^\s*(```|~~~)\s*\{?\s*(dataviewjs|dataview|tracker|templater|button|meta-bind-js|js-engine)\b", re.I)
EXEC_INLINE = [
    (re.compile(r"<%[\s\S]*?%>"), "Templater 语法 <% %>"),
    (re.compile(r"<\s*script\b", re.I), "<script> 标签"),
    (re.compile(r"<\s*iframe\b", re.I), "<iframe> 标签"),
    (re.compile(r"<\s*(object|embed)\b", re.I), "<object>/<embed> 标签"),
    (re.compile(r"\bon(load|error|click|mouseover)\s*=", re.I), "HTML 事件属性"),
    (re.compile(r"javascript\s*:", re.I), "javascript: 链接"),
    (re.compile(r"(?<!`)`=\s*[^`]+`|`\$=[^`]+`"), "Dataview 行内查询 `= …`"),
]


def unsafe_content(text, label="笔记"):
    """返回违规列表（空 = 干净）。代码围栏内只查语言标记，正文查全部规则。"""
    bad, fence, prose = [], None, []
    for i, line in enumerate(text.splitlines(), 1):
        if EXEC_FENCE.match(line):
            bad.append(f"{label} 第 {i} 行：不允许 ```{EXEC_FENCE.match(line)[2]} 代码块（会在 Obsidian 里执行）")
        m = re.match(r"^\s*(```|~~~)", line)
        if m:
            fence = None if fence == m[1] else (fence or m[1])
            prose.append("")
            continue
        prose.append("" if fence else line)
    for i, line in enumerate(prose, 1):
        for rx, what in EXEC_INLINE:
            if what.startswith("Dataview"):
                hit = rx.search(line)
            else:
                hit = rx.search(re.sub(r"`[^`]*`", "", line))
            if hit:
                bad.append(f"{label} 第 {i} 行：不允许 {what}（可执行或会加载外部内容），改成普通文字描述")
    return bad


def parse_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None, "缺少 frontmatter（文件必须以 --- 开头并以 --- 结束）"
    try:
        import yaml
        fm = yaml.safe_load(m[1])
        if not isinstance(fm, dict):
            return None, "frontmatter 不是键值对"
        return fm, None
    except ImportError:
        return {k: _scalar(raw) for k, raw in _fm_blocks(m[1])}, None
    except Exception as e:
        return None, f"frontmatter YAML 解析失败: {e}"


def to_sec(t):
    parts = [int(x) for x in t.split(":")]
    s = 0
    for p in parts:
        s = s * 60 + p
    return s


def link_timestamps(note, ctx):
    """把模型写的裸时间戳 [12:34] / [1:02:03] 转成可点击链接；已有链接的不动。"""
    tpl = ctx.get("ts_link") or ""
    if not tpl:
        return note
    return re.sub(r"(?<!\[)\[(\d{1,2}:\d{2}(?::\d{2})?)\](?![(\]])",
                  lambda m: f"[{m[1]}]({tpl.replace('{sec}', str(to_sec(m[1])))})", note)


def check_note(note, ctx, errs, warns):
    fm, err = parse_frontmatter(note)
    if err:
        errs.append(err); return {}
    for k in ["title", "source", "channel", "published", "created", "type", "tags"]:
        if k not in fm or fm[k] in (None, ""):
            errs.append(f"frontmatter 缺少 {k}")
    if isinstance(fm.get("tags"), list) and any(" " in str(t) for t in fm["tags"]):
        errs.append("tags 里不能有空格（Obsidian 会断开）")
    if "[!abstract]" not in note:
        errs.append("缺少 > [!abstract] 一句话总结")
    callouts = re.findall(r"^>\s*\[!(\w+)\]", note, re.M)
    if len(callouts) < 4:
        errs.append(f"callout 只有 {len(callouts)} 个，至少 4 个（abstract/info/example|warning/question|tip）")
    links = set(re.findall(r"\[\[([^\]|#]+)", note))
    if len(links) < 5:
        errs.append(f"双链只有 {len(links)} 个，至少 5 个核心概念要写成 [[概念]]")
    if len(links) > 30:
        warns.append(f"双链 {len(links)} 个偏多，可能稀释知识网")
    # 时间戳：[mm:ss](...t=Ns) 必须一致且不超过时长
    dur = ctx.get("duration_sec") or 0
    stamps = re.findall(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]\(([^)]+)\)", note)
    if len(stamps) < 5:
        errs.append(f"时间戳只有 {len(stamps)} 个，每个知识点都要带 [mm:ss]")
    for disp, url in stamps:
        sec = to_sec(disp)
        m = re.search(r"[?&]t=(\d+)", url)
        if not m:
            errs.append(f"时间戳 [{disp}] 的链接里没有 t= 参数"); continue
        if abs(int(m[1]) - sec) > 2:
            errs.append(f"时间戳 [{disp}] 显示 {sec}s 但链接是 t={m[1]}")
        if dur and sec > dur + 5:
            errs.append(f"时间戳 [{disp}] 超出视频时长 {ctx.get('duration')}")
    errs += unsafe_content(note)
    body = note.split("---", 2)[-1]
    if len(re.sub(r"\s", "", body)) < 1500:
        warns.append("正文不足 1500 字，深度可能不够")
    return fm


def check_spec(spec, errs, warns):
    if not isinstance(spec, dict) or not isinstance(spec.get("sections"), list):
        errs.append("canvas_spec.json 顶层必须是对象，且含 sections 数组")
        return
    secs = spec.get("sections") or []
    n0 = len(errs)
    # 必需字段：缺了 build_canvas 会抛 KeyError（traceback 不是可读的 ❌，回喂模型也是噪声）
    for i, sec in enumerate(secs, 1):
        if not isinstance(sec, dict):
            errs.append(f"第 {i} 个模块不是对象"); continue
        for f in ("key", "title"):
            if not isinstance(sec.get(f), str) or not sec.get(f).strip():
                errs.append(f"第 {i} 个模块缺少字段 {f}（须为非空字符串）")
        for j, pt in enumerate(sec.get("points") or [], 1):
            if not isinstance(pt, dict):
                errs.append(f"模块「{sec.get('title')}」第 {j} 个知识点不是对象"); continue
            for f in ("key", "text"):
                if not isinstance(pt.get(f), str) or not pt.get(f).strip():
                    errs.append(f"模块「{sec.get('title')}」第 {j} 个知识点缺少字段 {f}（须为非空字符串）")
    if len(errs) > n0:  # 只看本函数新增的字段错误；note 的错误不影响 Canvas 继续检查
        return
    if not 3 <= len(secs) <= 7:
        errs.append(f"Canvas 一级模块 {len(secs)} 个，要求 3–7 个")
    keys = set()
    for s in secs:
        keys.add(s.get("key"))
        pts = s.get("points") or []
        if not 2 <= len(pts) <= 6:
            errs.append(f"模块「{s.get('title')}」有 {len(pts)} 个知识点，要求 2–6 个")
        for p in pts:
            keys.add(p.get("key"))
            if len(p.get("text", "")) > 60:
                warns.append(f"知识点过长（{len(p['text'])} 字），Canvas 卡片会很高：{p['text'][:20]}…")
    rels = spec.get("relations") or []
    good = [r for r in rels if r.get("from") in keys and r.get("to") in keys and r.get("label")]
    if len(good) < 2:
        errs.append("跨模块关系至少 2 条，且 from/to 必须是已存在的 key、必须有 label")
    for r in rels:
        if r not in good:
            errs.append(f"无效关系: {r}")


def build_canvas(spec, note_file):
    W, GX, GY = 380, 60, 40
    nid = lambda: uuid.uuid4().hex[:16]
    h = lambda t: max(70, 30 + 26 * math.ceil(len(t) / 15))
    nodes, edges, ids = [], [], {}
    secs = spec["sections"]
    total = len(secs) * (W + GX) - GX
    root = nid()
    nodes.append({"id": root, "type": "file", "file": note_file,
                  "x": total // 2 - 300, "y": -480, "width": 600, "height": 400})
    for i, s in enumerate(secs):
        x, y = i * (W + GX), 0
        sid = nid(); ids[s["key"]] = sid
        t = "## " + s["title"]
        color = str(s.get("color") or (i % 6) + 1)
        nodes.append({"id": sid, "type": "text", "text": t, "x": x, "y": y,
                      "width": W, "height": h(t), "color": color})
        edges.append({"id": nid(), "fromNode": root, "fromSide": "bottom", "toNode": sid, "toSide": "top"})
        y += h(t) + GY
        prev = sid
        for p in s["points"]:
            pid = nid(); ids[p["key"]] = pid
            nodes.append({"id": pid, "type": "text", "text": p["text"], "x": x, "y": y,
                          "width": W, "height": h(p["text"]), "color": color})
            edges.append({"id": nid(), "fromNode": prev, "fromSide": "bottom", "toNode": pid, "toSide": "top"})
            y += h(p["text"]) + GY
            prev = pid
    for r in spec.get("relations", []):
        a, b = ids[r["from"]], ids[r["to"]]
        edges.append({"id": nid(), "fromNode": a, "fromSide": "right", "toNode": b, "toSide": "left",
                      "label": r["label"], "color": "1"})
    return {"nodes": nodes, "edges": edges}


def free_name(base):
    n, name = 1, base
    while os.path.exists(f"{VAULT}/{name}.md") or os.path.exists(f"{VAULT}/{name}.canvas"):
        n += 1; name = f"{base} ({n})"
    return name


def atomic_pair(writes):
    """C6：把 [(路径, 文本), …] 当一个事务写入。先全部写同目录 .tmp，再逐个 os.replace；
    中途任何一步失败：已替换的文件还原（原来不存在的删掉，覆盖过的写回旧内容），.tmp 全部清掉，再把异常抛出。"""
    done, tmps = [], []
    try:
        for path, data in writes:
            tmp = f"{path}.tmp"
            tmps.append(tmp)
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data)
        for path, _ in writes:
            old = None
            if os.path.exists(path):
                with open(path, "rb") as f:
                    old = f.read()
            os.replace(f"{path}.tmp", path)
            done.append((path, old))
    except BaseException:
        for path, old in reversed(done):
            try:
                if old is None:
                    os.remove(path)
                else:
                    with open(path, "wb") as f:
                        f.write(old)
            except OSError:
                pass
        for t in tmps:
            try:
                os.remove(t)
            except OSError:
                pass
        raise


# C5：frontmatter 里确定的字段由脚本从 ctx.json 写，模型写的同名字段一律被覆盖
FM_ORDER = ["title", "aliases", "source", "channel", "published", "duration", "created", "type", "tags"]
FM_KEY = re.compile(r"^([A-Za-z_][\w-]*):(.*)$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PLAIN = re.compile(r"^[\w\u3400-\u9fff/.-]+$")


def fm_fixed(ctx):
    """→ {字段: 值}；ctx 里没有值的字段不覆盖（保留模型写的，交给 check_note 判）。"""
    fixed = {"source": ctx.get("url"), "channel": ctx.get("channel"), "published": ctx.get("published"),
             "duration": ctx.get("duration"), "created": ctx.get("today"), "type": "video-note"}
    return {k: v for k, v in fixed.items() if v not in (None, "")}


def _fm_blocks(raw):
    """frontmatter 原文 → [(键, 原文值)]；续行（缩进或不像 键:）并入上一个键。"""
    out = []
    for line in raw.split("\n"):
        m = FM_KEY.match(line)
        if m:
            out.append([m[1], m[2].strip()])
        elif out:
            out[-1][1] += "\n" + line
    return [tuple(x) for x in out]


def _scalar(v):
    """宽松读一个值：双引号走 JSON 转义，单引号去引号，[a, b] 拆成列表。"""
    v = v.strip()
    if v.startswith('"'):
        try:
            return json.loads(v)
        except ValueError:
            return v[1:-1] if v.endswith('"') and len(v) > 1 else v[1:]
    if v.startswith("'") and v.endswith("'") and len(v) > 1:
        return v[1:-1].replace("''", "'")
    if v.startswith("[") and v.endswith("]"):
        return [_scalar(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"|[^,]+', v[1:-1]) if x.strip()]
    return v


def yq(v, bare_date=False):
    """安全的 YAML 标量：JSON 风格双引号字符串本身就是合法 YAML（引号、冒号、换行、# 、[ 都转义）。"""
    if v is None:
        return '""'
    v = str(v)
    if bare_date and DATE.match(v):
        return v
    return json.dumps(v, ensure_ascii=False)


def ylist(vals, plain=False):
    vals = vals if isinstance(vals, list) else [vals]
    return "[" + ", ".join(str(x) if plain and PLAIN.match(str(x)) else yq(x) for x in vals if str(x).strip()) + "]"


def normalize_frontmatter(note, ctx):
    """确定字段用 ctx 覆盖，title/aliases 重新安全序列化，其余字段（tags、status、canvas…）保留模型原文。
    → (新笔记, 被纠正的字段列表)。没有 frontmatter 时原样返回，交给 check_note 报错。"""
    m = re.match(r"^---\n(.*?)\n---\n", note, re.S)
    if not m:
        return note, []
    blocks = _fm_blocks(m[1])
    try:
        import yaml
        parsed = yaml.safe_load(m[1])
        parsed = parsed if isinstance(parsed, dict) else None
    except ImportError:
        parsed = None
    except Exception:
        parsed = None  # 模型写坏的 YAML（常见：标题里有未转义的引号或冒号）——按行宽松读
    val = lambda k, raw: parsed[k] if parsed is not None and k in parsed else _scalar(raw)
    raw = dict(blocks)
    fixed = fm_fixed(ctx)
    fixed_changed = []
    for k, v in fixed.items():
        old = raw.get(k)
        if old is None or str(val(k, old)) != str(v):
            fixed_changed.append(k)
    lines = []
    if "title" in raw:
        lines.append(f"title: {yq(val('title', raw['title']))}")
    if "aliases" in raw:
        a = val("aliases", raw["aliases"])
        lines.append(f"aliases: {ylist(a) if a not in (None, '') else '[]'}")
    for k in FM_ORDER[2:8]:
        if k in fixed:
            lines.append(f"{k}: {yq(fixed[k], bare_date=k in ('published', 'created'))}")
        elif k in raw:
            lines.append(f"{k}: {raw[k]}")
    if "tags" in raw:
        lines.append(f"tags: {raw['tags'] if parsed is not None else ylist(val('tags', raw['tags']), plain=True)}")
    for k, v in blocks:
        if k not in FM_ORDER:
            lines.append(f"{k}: {v}")
    return "---\n" + "\n".join(lines) + "\n---\n" + note[m.end():], fixed_changed


def main():
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(2)
    work, dry = sys.argv[1], "--dry-run" in sys.argv
    errs, warns = [], []
    ctx = json.load(open(f"{work}/ctx.json", encoding="utf-8"))
    for f in ["note.md", "canvas_spec.json"]:
        if not os.path.exists(f"{work}/{f}"):
            errs.append(f"缺少 {work}/{f}")
    if errs:
        die(errs, warns)
    note = link_timestamps(open(f"{work}/note.md", encoding="utf-8").read(), ctx)
    note, fm_changed = normalize_frontmatter(note, ctx)
    if fm_changed:
        warns.append(f"frontmatter 确定字段由脚本按 ctx.json 写入（纠正/补上：{', '.join(fm_changed)}）")
    note, n_aligned = align_links(note, vault_note_names())
    if n_aligned:
        warns.append(f"已把 {n_aligned} 个双链对上 vault 里已有笔记的确切文件名")
    try:
        spec = json.load(open(f"{work}/canvas_spec.json", encoding="utf-8"))
    except Exception as e:
        die([f"canvas_spec.json 不是合法 JSON: {e}"], warns)
    fm = check_note(note, ctx, errs, warns)
    check_spec(spec, errs, warns)
    if not os.path.isdir(VAULT):
        errs.append(f"vault 不存在: {VAULT}")
    if errs:
        die(errs, warns)

    title = re.sub(BAD, "", str(fm.get("title") or ctx["title"])).strip()
    while len(title.encode()) > 200:  # 文件名上限 255 字节，中文 3 字节/字；按字节截，不按字数
        title = title[:-1]
    title = title.rstrip(" -—:：,，")
    prev = f"{work}/result.json"
    if os.path.exists(prev) and os.path.exists(json.load(open(prev))["note"]):
        name = json.load(open(prev))["name"]  # 同一轮内重跑：更新自己刚写的文件，不再生成 (2)
    else:
        dup = None if os.environ.get("V2O_FORCE") else find_duplicate(
            os.environ.get("V2O_DEDUPE_DIR") or VAULT, url=ctx.get("url", ""),
            titles=[] if os.environ.get("V2O_LINK_ONLY") else [title, ctx.get("title")])
        if dup:
            line = f"{dup[0]}\t{dup[1]}"
            if not dry:
                open(f"{work}/duplicate.txt", "w", encoding="utf-8").write(line)
            print(f"⚠️ 重复，未写入：{dup[0]}（{dup[1]}）。这不是校验错误，不要修改标题重试，直接结束。", file=sys.stderr)
            sys.exit(5)
        name = free_name(f"{ctx['today']} {title}")
    canvas = build_canvas(spec, f"{name}.md")
    json.loads(json.dumps(canvas))  # 自检
    note = re.sub(r"^canvas:.*$", f'canvas: "[[{name}.canvas]]"', note, count=1, flags=re.M)
    if not re.search(r"^canvas:", note, re.M):
        note = note.replace("\n---\n", f'\ncanvas: "[[{name}.canvas]]"\n---\n', 1)

    for w in warns:
        print("⚠️ ", w, file=sys.stderr)
    result = {"note": f"{VAULT}/{name}.md", "canvas": f"{VAULT}/{name}.canvas", "name": name,
              "points": sum(len(s["points"]) for s in spec["sections"]),
              "unverified": note.count("待核实"), "warnings": len(warns), "dry_run": dry}
    if not dry:
        # 先写临时文件再改名（Obsidian 读不到半个文件）；笔记和 Canvas 一起成功或一起回滚（C6）
        atomic_pair([(result["note"], note), (result["canvas"], json.dumps(canvas, ensure_ascii=False, indent=2))])
        json.dump(result, open(f"{work}/result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
