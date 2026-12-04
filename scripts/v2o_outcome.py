#!/usr/bin/env python3
"""结果信号：笔记写进 vault 之后，你有没有用它（2026-11-29，外部评审建议「先让真实使用量涨起来」）

项目目的是「这篇笔记之后会不会翻、会不会用」，现有指标只衡量「像不像一篇好笔记」。这里按事实记录，不要求打分：
写入时留一份快照，之后比对 vault 里的现状——被删、被大改、被挪走、status 被改（如 待复习 → 已复习）。
被删或大改的就是质量差的真实样本，也是深度指标实验缺的自然负样本。

用法:
  v2o_outcome.py snap <工作目录>        写入成功后由 v2o_run 调用：按 result.json 记快照
  v2o_outcome.py init                   给缓存里已有 result.json、vault 里还在的笔记补快照（以「现在」为基线）
  v2o_outcome.py report                 各笔记现状：没动 / 改过（改动比例）/ 挪了 / 改名 / 删了 / status 变了 / 评分
  v2o_outcome.py rate <笔记名或链接片段> good|bad [备注]   想标的时候才标，不强求
数据: $V2O_STATE/outcome.jsonl（快照与评分，追加写）、$V2O_STATE/outcome/<id>.md（写入时的原文）；
      V2O_STATE 默认 ~/.local/share/v2o，旧版放在 $V2O_CACHE 的会在第一次运行时自动迁过去
查找: 先在 V2O_DEDUPE_DIR（没有就 V2O_VAULT）里按文件名找，找不到再按 frontmatter 的 source 链接找（改了名也能认出）。
"""
import collections, difflib, glob, hashlib, json, os, re, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import v2o_runs as runs  # noqa: E402

CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))  # 只用来找各工作目录的 result.json
STATE = runs.state_dir()
LOG = f"{STATE}/outcome.jsonl"
SNAPS = f"{STATE}/outcome"
ROOT = os.path.expanduser(os.environ.get("V2O_DEDUPE_DIR") or os.environ.get("V2O_VAULT") or "~/Documents/Obsidian")
BIG_EDIT = 0.30  # 改动比例超过它算「大改」


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def append(rec):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load():
    if not os.path.exists(LOG):
        return []
    with open(LOG, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def front(text, key):
    m = re.search(rf'^{key}:\s*"?(.*?)"?\s*$', text.split("\n---", 1)[0], re.M)
    return m[1] if m else ""


def snap_file(wid, path, source):
    text = open(path, encoding="utf-8").read()
    os.makedirs(SNAPS, exist_ok=True)
    with open(f"{SNAPS}/{wid}.md", "w", encoding="utf-8") as f:
        f.write(text)
    rec = {"ts": now(), "id": wid, "name": os.path.splitext(os.path.basename(path))[0], "url": front(text, "source"),
           "dir": os.path.relpath(os.path.dirname(path), ROOT) if path.startswith(ROOT) else "",
           "status": front(text, "status"), "chars": len(text), "sha": hashlib.sha1(text.encode()).hexdigest()[:12],
           "source": source}
    append(rec)
    return rec


def snap(W):
    """写入成功后调用；任何异常都吞掉——记录失败不能影响处理本身。"""
    try:
        r = json.load(open(f"{W}/result.json", encoding="utf-8"))
        p = r.get("note") or ""
        if r.get("dry_run") or not os.path.isfile(p):
            p = find(r.get("name", ""), "")
        if p:
            snap_file(os.path.basename(W.rstrip("/")), p, "live")
    except Exception as e:
        print(f"v2o_outcome: 快照失败 {type(e).__name__}: {e}", file=sys.stderr)


def find(name, url):
    hits = glob.glob(f"{glob.escape(ROOT)}/**/{glob.escape(name)}.md", recursive=True) if name else []
    if hits:
        return hits[0]
    if url:  # 只认 frontmatter 里 source 等于这个链接的笔记（收件箱等文件里也会出现链接）
        for p in glob.glob(f"{glob.escape(ROOT)}/**/*.md", recursive=True):
            try:
                with open(p, encoding="utf-8") as f:
                    head = f.read(4000)
            except OSError:
                continue
            if head.startswith("---") and front(head, "source") == url:
                return p
    return None


def init():
    have = {r["id"] for r in load() if "sha" in r}
    n = 0
    for rp in sorted(glob.glob(f"{CACHE}/*/result.json")):
        wid = os.path.basename(os.path.dirname(rp))
        if wid in have:
            continue
        if wid.startswith("github-"):  # 仓库笔记是另一套产出，先不跟踪
            continue
        try:
            r = json.load(open(rp, encoding="utf-8"))
            url = json.load(open(f"{os.path.dirname(rp)}/ctx.json", encoding="utf-8")).get("url", "")
        except (OSError, ValueError):
            continue
        if r.get("dry_run") or "/canary/" in (r.get("note") or "") or "scratchpad" in (r.get("note") or ""):
            continue
        p = find(r.get("name", ""), url)
        if p:
            snap_file(wid, p, "init"); n += 1
    print(f"补快照 {n} 篇（以现在为基线；之前的改动看不到）")


def changed_ratio(a, b):
    return 1 - difflib.SequenceMatcher(None, a.splitlines(), b.splitlines(), autojunk=False).ratio()


def state(rec):
    """→ (状态, 说明)"""
    p = find(rec["name"], "")
    renamed = False
    if not p:
        p = find("", rec.get("url", ""))
        renamed = bool(p)
    if not p:
        return "deleted", ""
    text = open(p, encoding="utf-8").read()
    tags = []
    if renamed:
        tags.append(f"改名为「{os.path.splitext(os.path.basename(p))[0]}」")
    d = os.path.relpath(os.path.dirname(p), ROOT) if p.startswith(ROOT) else ""
    if rec.get("dir") is not None and d != rec.get("dir"):
        tags.append(f"挪到 {d or '根目录'}")
    st = front(text, "status")
    if st != rec.get("status"):
        tags.append(f"status {rec.get('status') or '空'} → {st or '空'}")
    if hashlib.sha1(text.encode()).hexdigest()[:12] == rec["sha"]:
        return ("moved" if tags else "untouched"), "；".join(tags)
    try:
        orig = open(f"{SNAPS}/{rec['id']}.md", encoding="utf-8").read()
        cr = changed_ratio(orig, text)
    except OSError:
        cr = None
    if cr is not None:
        tags.insert(0, f"改动 {cr:.0%}")
    return ("big_edit" if cr is not None and cr > BIG_EDIT else "edited"), "；".join(tags)


LABEL = {"untouched": "没动", "moved": "挪了 / 改名 / status 变了（内容没改）", "edited": "小改",
         "big_edit": f"大改（>{BIG_EDIT:.0%}）", "deleted": "删了"}


def report():
    recs = load()
    snaps = {}
    for r in recs:
        if "sha" in r:
            snaps[r["id"]] = r  # 同一条重跑以最后一次快照为准
    rates = collections.defaultdict(list)
    for r in recs:
        if "rate" in r:
            rates[r["id"]].append(r)
    if not snaps:
        return "还没有快照：新写入的笔记会自动记录；已有笔记可运行 v2o outcome init 补基线。"
    rows = []
    for wid, r in snaps.items():
        s, note = state(r)
        rows.append((s, r, note))
    c = collections.Counter(s for s, _, _ in rows)
    live = sum(1 for _, r, _ in rows if r.get("source") == "live")
    out = [f"跟踪 {len(rows)} 篇（写入时快照 {live}，补基线 {len(rows) - live}）："]
    for k in ("untouched", "moved", "edited", "big_edit", "deleted"):
        if c.get(k):
            out.append(f"  {c[k]:4d}  {LABEL[k]}")
    st = [(r, n) for s, r, n in rows if "status" in n]
    if st:
        out.append(f"\nstatus 被改过的 {len(st)} 篇（通常说明你复习过）")
    detail = [(s, r, n) for s, r, n in rows if s in ("big_edit", "deleted", "edited")]
    if detail:
        out.append("\n改过或删了的：")
        for s, r, n in sorted(detail, key=lambda x: ("deleted", "big_edit", "edited").index(x[0])):
            out.append(f"  [{LABEL[s]}] {r['name'][:60]}  {n}")
    if rates:
        g = sum(1 for v in rates.values() if v[-1]["rate"] == "good")
        out.append(f"\n评分：good {g}，bad {len(rates) - g}")
        for wid, v in rates.items():
            if v[-1]["rate"] == "bad":
                out.append(f"  bad：{snaps.get(wid, {}).get('name', wid)[:60]}  {v[-1].get('note', '')}")
    return "\n".join(out)


def rate(key, val, note=""):
    if val not in ("good", "bad"):
        print("评分只能是 good 或 bad", file=sys.stderr); return 2
    snaps = {r["id"]: r for r in load() if "sha" in r}
    hits = [r for r in snaps.values() if key in r["name"] or (r.get("url") and key in r["url"]) or key == r["id"]]
    if len(hits) != 1:
        print(f"「{key}」匹配到 {len(hits)} 篇，请写得更具体：" + "；".join(h["name"][:40] for h in hits[:5]), file=sys.stderr)
        return 1
    append({"ts": now(), "id": hits[0]["id"], "rate": val, "note": note})
    print(f"已记录 {val}：{hits[0]['name']}")
    return 0


def main():
    a = sys.argv[1:] or ["report"]
    runs.migrate(CACHE, STATE)
    if a[0] == "snap" and len(a) > 1:
        snap(a[1])
    elif a[0] == "init":
        init()
    elif a[0] == "report":
        print(report())
    elif a[0] == "rate" and len(a) >= 3:
        sys.exit(rate(a[1], a[2], " ".join(a[3:])))  # exit: 0,1,2
    else:
        print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main()
