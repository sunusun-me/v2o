#!/usr/bin/env python3
"""仓库笔记的校验 + 写入（确定性）

用法: r2o_finalize.py <工作目录> [--dry-run]
读取: ctx.json, out/overview.md, out/modules/*.md, out/canvas_spec.json
写入: $VAULT/<总览名>.md + .canvas（根目录），模块笔记写入 $VAULT/$V2O_REPO_DIR/<总览名>/
      代码引用 [path:12] / [path:12-30] 自动转成指向该 commit 的 GitHub 固定链接
      同名文件已存在时自动改名并同步改写所有双链；永不覆盖
退出码: 0 成功 / 1 校验失败（vault 不改动）
"""
import glob, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from v2o_finalize import VAULT, BAD, parse_frontmatter, check_spec, build_canvas, die, unsafe_content  # noqa: E402

REPO_DIR = os.environ.get("V2O_REPO_DIR", "repos")
REF_RE = re.compile(r"(?<![\[\w])\[((?:[\w.@+-]+/)*[\w.@+-]+):(\d+)(?:-(\d+))?\](?![(\]])")
SKIP_VAULT = {".obsidian", ".git", ".trash", "node_modules"}


def refs(text):
    return REF_RE.findall(text)


def check_refs(text, label, ctx, lines_cache, errs):
    found = refs(text)
    for path, s, e in found:
        full = os.path.join(ctx["src"], path)
        if path not in lines_cache:
            try:
                lines_cache[path] = sum(1 for _ in open(full, "rb")) if os.path.isfile(full) else None
            except OSError:
                lines_cache[path] = None
        n = lines_cache[path]
        if n is None:
            errs.append(f"{label}: 引用的文件不存在 [{path}:{s}]（路径要从仓库根目录写起）")
        elif int(s) > n or (e and (int(e) > n or int(e) < int(s))):
            errs.append(f"{label}: [{path}:{s}{'-' + e if e else ''}] 超出文件长度（{n} 行）")
    return len(found)


def linkify(text, ctx):
    tpl = ctx["code_link"]
    def rep(m):
        path, s, e = m[1], m[2], m[3]
        url = tpl.replace("{path}", path).replace("{start}", s).replace("{end}", f"-L{e}" if e else "")
        return f"[{path}:{s}{'-' + e if e else ''}]({url})"
    return REF_RE.sub(rep, text)


def vault_names():
    names = set()
    for d, dirs, files in os.walk(VAULT):
        dirs[:] = [x for x in dirs if x not in SKIP_VAULT]
        names |= {f[:-3] for f in files if f.endswith(".md")}
    return names


def links_to(text, name):
    return re.search(r"\[\[" + re.escape(name) + r"(?:[|#\]])", text) is not None


def main():
    work, dry = sys.argv[1], "--dry-run" in sys.argv
    ctx = json.load(open(f"{work}/ctx.json", encoding="utf-8"))
    out = f"{work}/out"
    errs, warns, lc = [], [], {}
    if not os.path.exists(f"{out}/overview.md"):
        die([f"缺少 {out}/overview.md"], [])
    ov = open(f"{out}/overview.md", encoding="utf-8").read()
    mods = {}
    for p in sorted(glob.glob(f"{out}/modules/*.md")):
        t = open(p, encoding="utf-8").read()
        fm, err = parse_frontmatter(t)
        if err:
            errs.append(f"{os.path.basename(p)}: {err}"); continue
        title = re.sub(BAD, "", str(fm.get("title") or "")).strip()
        if not title:
            errs.append(f"{os.path.basename(p)}: frontmatter 缺 title"); continue
        mods[ctx["module_prefix"] + title] = (p, t)
    if not 3 <= len(mods) <= 8:
        errs.append(f"模块笔记 {len(mods)} 篇，要求 3–8 篇（out/modules/*.md）")

    # 总览
    fm, err = parse_frontmatter(ov)
    if err:
        errs.append("overview.md: " + err)
    else:
        for k in ["title", "source", "commit", "created", "type", "tags"]:
            if not fm.get(k):
                errs.append(f"overview.md: frontmatter 缺 {k}")
    errs += unsafe_content(ov, "overview.md")
    if "[!abstract]" not in ov:
        errs.append("overview.md: 缺少 > [!abstract]")
    if len(re.findall(r"^>\s*\[!(\w+)\]", ov, re.M)) < 3:
        errs.append("overview.md: callout 少于 3 个")
    if "可迁移" not in ov:
        errs.append("overview.md: 缺少「可迁移到我的项目」部分")
    if check_refs(ov, "overview.md", ctx, lc, errs) < 5:
        errs.append("overview.md: 代码引用少于 5 处，格式 [路径:行号] 或 [路径:起-止]")
    for name in mods:
        if not links_to(ov, name):
            errs.append(f"overview.md: 没有链接到模块笔记 [[{name}]]")

    # 模块
    for name, (p, t) in mods.items():
        lb = os.path.basename(p)
        errs += unsafe_content(t, lb)
        if check_refs(t, lb, ctx, lc, errs) < 5:
            errs.append(f"{lb}: 代码引用少于 5 处")
        if len(re.sub(r"\s", "", t.split("---", 2)[-1])) < 800:
            errs.append(f"{lb}: 正文不足 800 字，模块笔记要讲清机制")
        if not links_to(t, ctx["overview_name"]):
            errs.append(f"{lb}: 没有链回总览 [[{ctx['overview_name']}]]")
        if not any(links_to(t, other) for other in mods if other != name):
            errs.append(f"{lb}: 至少要链接 1 篇其他模块笔记（模块间互相双链）")

    spec = None
    try:
        spec = json.load(open(f"{out}/canvas_spec.json", encoding="utf-8"))
        check_spec(spec, errs, warns)
        for s in spec.get("sections", []):
            if s.get("note") and ctx["module_prefix"] + s["note"] not in mods:
                errs.append(f"canvas_spec: 模块「{s['note']}」没有对应的模块笔记")
    except FileNotFoundError:
        errs.append("缺少 out/canvas_spec.json")
    except json.JSONDecodeError as e:
        errs.append(f"canvas_spec.json 不是合法 JSON: {e}")
    if not os.path.isdir(VAULT):
        errs.append(f"vault 不存在: {VAULT}")
    if errs:
        die(errs, warns)

    # 定名：同名已存在就改名，然后全局改写双链
    existing = vault_names()
    rename = {}
    base, n, ovn = ctx["overview_name"], 1, ctx["overview_name"]
    while ovn in existing or os.path.exists(f"{VAULT}/{ovn}.canvas") or os.path.exists(f"{VAULT}/{REPO_DIR}/{ovn}"):
        n += 1; ovn = f"{base} ({n})"
    rename[base] = ovn
    for name in mods:
        new, k = name, 1
        while new in existing:
            k += 1; new = f"{name} ({ctx['today']}{'' if k == 2 else f'-{k - 1}'})"
        rename[name] = new

    def relink(text):
        for old, new in sorted(rename.items(), key=lambda kv: -len(kv[0])):
            if old != new:
                text = re.sub(r"\[\[" + re.escape(old) + r"(?=[|#\]])", "[[" + new, text)
        return linkify(text, ctx)

    folder = f"{VAULT}/{REPO_DIR}/{ovn}"
    for s in spec["sections"]:
        if s.get("note"):
            s["title"] = f"[[{rename[ctx['module_prefix'] + s['note']]}|{s['title']}]]"
    canvas = build_canvas(spec, f"{ovn}.md")
    ov = relink(ov)
    ov = re.sub(r"^canvas:.*$", f'canvas: "[[{ovn}.canvas]]"', ov, count=1, flags=re.M)
    if not re.search(r"^canvas:", ov, re.M):
        ov = ov.replace("\n---\n", f'\ncanvas: "[[{ovn}.canvas]]"\n---\n', 1)

    writes = [(f"{folder}/{rename[name]}.md", relink(t)) for name, (p, t) in mods.items()]
    writes += [(f"{VAULT}/{ovn}.md", ov), (f"{VAULT}/{ovn}.canvas", json.dumps(canvas, ensure_ascii=False, indent=2))]
    notes_text = "".join(t for _, t in writes[:-1])  # 不含 canvas
    n_refs = len(re.findall(r"\]\(https://github\.com/", notes_text))
    n_unv = notes_text.count("待核实")
    result = {"name": ovn, "note": f"{VAULT}/{ovn}.md", "canvas": f"{VAULT}/{ovn}.canvas", "folder": folder,
              "modules": [rename[m] for m in mods], "points": len(mods), "code_refs": n_refs,
              "unverified": n_unv, "warnings": len(warns), "dry_run": dry,
              "summary": f"{len(mods)} 篇模块笔记 · {n_refs} 处代码引用 · 待核实 {n_unv} · 警告 {len(warns)}"}
    for w in warns:
        print("⚠️ ", w, file=sys.stderr)
    if not dry:
        os.makedirs(folder, exist_ok=True)
        for path, data in writes:
            open(path + ".tmp", "w", encoding="utf-8").write(data)
            os.replace(path + ".tmp", path)
        json.dump(result, open(f"{work}/result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
