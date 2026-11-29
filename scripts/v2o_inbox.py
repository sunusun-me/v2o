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
"""
import re, sys, os, time
from datetime import date

from v2o_dedupe import norm_url

URL_RE = re.compile(r"https?://\S+")
DONE_H, MAX_FAIL = "## 已处理", 3
SERIES_MARK = "<!-- v2o:series -->"
PERMANENT = "永久失败："  # v2o_run 给疑似永久失败加的前缀


def read(p):
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w", encoding="utf-8").write(
            "# 待处理视频\n\n把链接一行一个贴在这里，后面可写关注点。\n\n" + DONE_H + "\n")
    return open(p, encoding="utf-8").read().split("\n")


def write(p, lines):
    open(p + ".tmp", "w", encoding="utf-8").write("\n".join(lines))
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
                if why.startswith(PERMANENT) and PERMANENT in lines[i]:  # 连续两次都判为永久失败才记满
                    n = max(n, MAX_FAIL)
                lines[i] = f"{l} <!-- v2o失败×{n}: {why} -->"
        write(inbox, lines)


if __name__ == "__main__":
    main()
