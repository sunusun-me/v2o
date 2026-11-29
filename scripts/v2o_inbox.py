#!/usr/bin/env python3
"""收件箱管理。格式（随手粘链接即可，后面可选写上你关心的角度）：

    - https://www.youtube.com/watch?v=xxx
    - [ ] https://youtu.be/yyy 重点看估值方法

用法:
  v2o_inbox.py list  <inbox>                 → 每行输出 "URL\\t来源\\t关注点"（来源是 series 或 -）
  v2o_inbox.py done  <inbox> <URL> <笔记名>  → 移到「## 已处理」并链到笔记
  v2o_inbox.py fail  <inbox> <URL> <原因>    → 原地记失败次数，满 3 次不再自动重试；连续两次原因都以「永久失败：」开头时直接记满
  v2o_inbox.py retry <inbox> [URL]          → 清掉失败标记（不给 URL 就清掉全部），让它重新参与自动处理
  v2o_inbox.py has   <inbox> <URL>           → 待办里已有同一链接时退出码 0，否则 1
  v2o_inbox.py skip  <inbox> <URL>…|--flagged → 把链接（或所有带「疑似会员专属」提示的待办）移到「已排除」文件
                                                （V2O_SKIPPED，默认与收件箱同目录的 v2o-skipped.md）；不删除，合集标记一并保留
  v2o_inbox.py unskip <inbox> <URL>…|--all  → 从「已排除」挪回收件箱待办（保留合集标记，去掉提示，下次 skip --flagged 不会再挑中）
  v2o_inbox.py out   <inbox>                 → 失败满 3 次、已退出自动处理（出局）的条目数和前几条
"""
import re, sys, os, time
from datetime import date

from v2o_dedupe import norm_url

URL_RE = re.compile(r"https?://\S+")
DONE_H, MAX_FAIL = "## 已处理", 3
SERIES_MARK = "<!-- v2o:series -->"
PERMANENT = "永久失败："  # v2o_run 给疑似永久失败加的前缀
HINT_RE = re.compile(r"<!-- v2o提示:(\w+) -->")  # 合集导入时 yt-dlp 的 availability 提示（疑似会员专属等）；只是提示，不影响处理


def skipped_path(inbox):
    return os.path.expanduser(os.environ.get("V2O_SKIPPED") or os.path.join(os.path.dirname(inbox), "v2o-skipped.md"))


def park(inbox, items):
    """把 [(链接, 原因, 标题[, 是否合集])] 追加进「已排除」文件。不删除任何信息，v2o unskip 可以挪回去。"""
    if not items:
        return
    p = skipped_path(inbox)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    new = not os.path.exists(p)
    with open(p, "a", encoding="utf-8") as f:
        if new:
            f.write("# 已排除的视频\n\n导入时被提示为会员专属等、你选择排除的视频。要处理的话把整行挪回收件箱。\n\n")
        for u, why, title, *rest in items:  # 外部评审 #9：合集标记要跟着走，不然挪回来后不再按合集（只链接）处理
            mark = f" {SERIES_MARK}" if rest and rest[0] else ""
            f.write(f"- {u} <!-- v2o提示:{why} -->{mark} {date.today()} {title}".rstrip() + "\n")


def read(p):
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w", encoding="utf-8").write(
            "# 待处理视频\n\n把链接一行一个贴在这里，后面可写关注点。\n\n" + DONE_H + "\n")
    return open(p, encoding="utf-8").read().split("\n")


def write(p, lines):
    """原子写入（外部评审 #4）：写满、flush、fsync、核对大小后再替换；任何一步失败都抛异常，原文件不动。"""
    data = "\n".join(lines).encode("utf-8")
    with open(p + ".tmp", "wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    if os.path.getsize(p + ".tmp") != len(data):
        raise OSError(f"写入 {p}.tmp 不完整")
    os.replace(p + ".tmp", p)


def pending(lines, include_failed=False):
    out = []
    for i, l in enumerate(lines):
        if l.strip() == DONE_H:
            break
        m = URL_RE.search(l)
        if not m or re.match(r"\s*[-*]\s*\[x\]", l, re.I):
            continue
        fails = re.search(r"v2o失败×(\d+)", l)
        if fails and int(fails[1]) >= MAX_FAIL and not include_failed:
            continue
        focus = re.sub(r"<!--.*?-->", "", l[m.end():]).strip()
        out.append((i, m[0].rstrip(").,，。"), focus))
    return out


def main():
    cmd, inbox = sys.argv[1], sys.argv[2]
    lines = read(inbox)
    if cmd == "list":
        for i, url, focus in pending(lines):
            print(f"{url}\t{'series' if SERIES_MARK in lines[i] else '-'}\t{focus}")
    elif cmd == "has":
        sys.exit(0 if norm_url(sys.argv[3]) in [norm_url(u) for _, u, _ in pending(lines)] else 1)  # exit: 0,1
    elif cmd == "done":
        url, name = sys.argv[3], sys.argv[4]
        hit = [i for i, u, _ in pending(lines) if u == url]
        for i in reversed(hit):
            del lines[i]
        if DONE_H not in [l.strip() for l in lines]:
            lines += ["", DONE_H]
        j = [l.strip() for l in lines].index(DONE_H)
        lines.insert(j + 1, f"- [x] {date.today()} [[{name}]] ← {url}")
        write(inbox, lines)
    elif cmd == "add":  # v2o add 用：插到「## 已处理」之前，走原子写入
        line = " ".join(sys.argv[3:])
        k = next((i for i, l in enumerate(lines) if l.strip() == DONE_H), None)
        if k is None:  # 排版与旧版一致：末尾空行去掉再追加；有标题时插在标题前并空一行
            while lines and not lines[-1].strip():
                lines.pop()
            lines += [line]
        else:
            lines[k:k] = [line, ""]
        write(inbox, lines)
    elif cmd == "skip":
        want = sys.argv[3:]
        if not want:
            print(__doc__); sys.exit(2)  # exit: 2
        flagged = want == ["--flagged"]
        hits = [(i, u) for i, u, _ in pending(lines) if (flagged and HINT_RE.search(lines[i])) or (not flagged and u in want)]
        park(inbox, [(u, (HINT_RE.search(lines[i]) or [None, "手动排除"])[1], "", SERIES_MARK in lines[i]) for i, u in hits])
        for i, _ in reversed(hits):
            del lines[i]
        write(inbox, lines)
        print(f"已排除 {len(hits)} 条 → {skipped_path(inbox)}" if hits else "没有匹配的待办")
    elif cmd == "unskip":
        want = sys.argv[3:]
        if not want:
            print(__doc__); sys.exit(2)  # exit: 2
        sp = skipped_path(inbox)
        sk = open(sp, encoding="utf-8").read().split("\n") if os.path.exists(sp) else []
        have = {norm_url(u) for _, u, _ in pending(lines)}
        keys = {norm_url(u) for u in want}
        back, keep = [], []
        for l in sk:
            m = URL_RE.match(l.strip()[2:]) if l.strip().startswith("- ") else None
            u = m[0] if m else None
            if u and (want == ["--all"] or norm_url(u) in keys):
                if norm_url(u) not in have:
                    back.append(f"- {u}" + (f" {SERIES_MARK}" if SERIES_MARK in l else ""))
                    have.add(norm_url(u))
            else:
                keep.append(l)
        if back:
            k = next((i for i, l in enumerate(lines) if l.strip() == DONE_H), len(lines))
            lines[k:k] = back + [""]
            write(inbox, lines)  # 先写收件箱，再从已排除里删：中途失败最多重复一条，不会丢
        if len(keep) != len(sk):
            write(sp, keep)
        print(f"已挪回收件箱 {len(back)} 条" if back else "已排除文件里没有匹配的链接（或收件箱里已经有了）")
    elif cmd == "out":  # 外部评审 #3：出局的条目在 status 里看得见
        dead = [(u, re.search(r"v2o失败×\d+: (.*?) -->", lines[i])) for i, u, _ in pending(lines, include_failed=True)
                if (m := re.search(r"v2o失败×(\d+)", lines[i])) and int(m[1]) >= MAX_FAIL]
        if dead:
            print(f"出局：{len(dead)} 条失败满 {MAX_FAIL} 次，不再自动处理（v2o retry [链接] 放回）")
            for u, why in dead[:5]:
                print(f"  出局 {u}" + (f" — {why[1]}" if why else ""))
    elif cmd == "age":  # 第六轮 #10：条目没有加入日期，用文件修改时间当「最老一条」的下限
        n = len(pending(lines))
        if n:
            days = (time.time() - os.path.getmtime(inbox)) / 86400
            print(f"积压：{n} 条待办，收件箱 {days:.0f} 天没改动" + ("（可能在悄悄积压）" if days >= 3 else ""))
    elif cmd == "retry":
        url = sys.argv[3] if len(sys.argv) > 3 else None
        n = 0
        for i, u, _ in pending(lines, include_failed=True):
            if (url is None or u == url or norm_url(u) == norm_url(url)) and "v2o失败" in lines[i]:
                lines[i] = re.sub(r"\s*<!-- v2o失败.*?-->", "", lines[i]); n += 1
        write(inbox, lines)
        print(f"已清掉 {n} 条的失败标记")
    elif cmd == "fail":
        url, why = sys.argv[3], " ".join(sys.argv[4:])[:80]
        for i, u, _ in pending(lines):
            if u == url:
                l = re.sub(r"\s*<!-- v2o失败.*?-->", "", lines[i])
                m = re.search(r"v2o失败×(\d+)", lines[i])
                n = int(m[1]) + 1 if m else 1
                prev = re.search(r"v2o失败×\d+: (.*?) -->", lines[i])
                # 连续两次都判为永久失败才记满；只看上一次的原因，中间夹别的原因不算（取自外部评审补丁）
                if why.startswith(PERMANENT) and prev and prev[1].startswith(PERMANENT):
                    n = max(n, MAX_FAIL)
                lines[i] = f"{l} <!-- v2o失败×{n}: {why} -->"
        write(inbox, lines)


if __name__ == "__main__":
    main()
