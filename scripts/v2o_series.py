#!/usr/bin/env python3
"""合集追加：列出合集清单，只把新视频放进收件箱，不下载也不调模型

用法: v2o_series.py <inbox> <查重目录> [合集链接] [--limit N] [--all] [--skip-flagged]
  不写链接       检查博主名录里的所有链接
  写链接         检查这个链接，成功后自动加入名录
  --limit N      第一次导入时只取清单前 N 条（默认 10），其余记为已见；0 表示只建基线
  --all          把清单里还没有笔记的视频全部加入收件箱
  会员提示       availability 明确是会员专属 / 需登录 / 私享的条目：默认照常加入收件箱，只在那一行加
                 「<!-- v2o提示:subscriber_only -->」并在结尾汇总提示；字段缺失一律当作公开（它不可靠，B 站也没有）
  --skip-flagged 这些条目改为不进收件箱，记进 V2O_SKIPPED（默认与收件箱同目录的 v2o-skipped.md），可手动加回
名录: V2O_CREATORS 指向的 Markdown，每行一个链接，如「- AI 工具 · wow · <链接>」；# 开头的行不生效
状态: ~/.config/v2o/series.json（V2O_SERIES_STATE 可改）记录每个合集见过的视频
退出码: 0 全部成功 / 2 参数错误 / 4 有合集读取失败（该合集的状态不变）
"""
import argparse, json, os, re, subprocess, sys, time
from datetime import date

import v2o_inbox as inbox_lib
from v2o_dedupe import cookie_args, norm_url, read_meta

STATE = os.path.expanduser(os.environ.get("V2O_SERIES_STATE", "~/.config/v2o/series.json"))
MARK = inbox_lib.SERIES_MARK
CREATORS = os.path.expanduser(os.environ.get("V2O_CREATORS", ""))
SPACE_PAGE, SPACE_RETRY = 30, (20, 60, 120)
ROSTER_HEAD = """# 博主名录

v2o -s 每次检查这里的链接，只把新视频放进收件箱。一行一个，格式：- 分类 · 名字 · 链接
删除一行就停止跟进；行首加 # 暂停。

"""


GATED = {"subscriber_only", "premium_only", "needs_auth", "private"}  # yt-dlp availability 取值；缺失不等于公开


def list_series(url):
    """返回 (合集标题, [条目])，条目 = {"url", "title", "availability"}，顺序与清单一致；失败时抛 RuntimeError。
    不在这里过滤：availability 只是提示，缺失不等于公开，要不要跳过由用户决定（见 update_one / v2o skip）。"""
    cmd = ["yt-dlp", "--flat-playlist", "--dump-single-json", "--no-warnings", url] + cookie_args()
    space = "space.bilibili.com/" in url and "/lists/" not in url and "detail" not in url
    if space:  # 翻页越多越容易触发 412；新视频都在第一页
        cmd += ["--playlist-end", str(SPACE_PAGE)]
    for wait in (*SPACE_RETRY, None) if space else (None,):
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode == 0 or wait is None or "412" not in r.stderr:
            break
        print(f"B 站风控 412，{wait} 秒后重试：{url}", file=sys.stderr)
        time.sleep(wait)
    if r.returncode != 0:
        err = (r.stderr.strip().splitlines() or ["未知错误"])[-1]
        hint = "（B 站间歇风控，下次运行会自动再试）" if "412" in err else ""
        raise RuntimeError(err[:160] + hint)
    data = json.loads(r.stdout)
    if data.get("_type") != "playlist":
        raise RuntimeError("这是单个视频，不是合集，请用 v2o add")
    entries = [{"url": e.get("webpage_url") or e.get("url"), "title": e.get("title") or "",
                "availability": e.get("availability")} for e in data.get("entries") or [] if e]
    return data.get("title") or url, [e for e in entries if e["url"]]


def read_roster():
    if not os.path.exists(CREATORS):
        return []
    urls = []
    for line in open(CREATORS, encoding="utf-8"):
        m = re.search(r"https?://\S+", line)
        if m and not line.lstrip().startswith("#") and m[0] not in urls:
            urls.append(m[0])
    return urls


def add_to_roster(url, title):
    os.makedirs(os.path.dirname(CREATORS), exist_ok=True)
    new = not os.path.exists(CREATORS)
    with open(CREATORS, "a", encoding="utf-8") as f:
        f.write((ROSTER_HEAD if new else "") + f"- 未分类 · {title} · {url}\n")


def known_sources(root):
    out = set()
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        for f in files:
            if f.endswith(".md"):
                source = read_meta(os.path.join(d, f))[0]
                if source:
                    out.add(norm_url(source))
    return out


def add_to_inbox(path, entries):
    lines = inbox_lib.read(path)
    heads = [l.strip() for l in lines]
    at = heads.index(inbox_lib.DONE_H) if inbox_lib.DONE_H in heads else len(lines)
    lines[at:at] = [f"- {e['url']} {MARK}" + (f" <!-- v2o提示:{e['availability']} -->" if e["availability"] in GATED else "")
                    for e in entries] + [""]
    inbox_lib.write(path, lines)


def update_one(url, state, a, sources):
    title, entries = list_series(url)
    urls = [e["url"] for e in entries]
    by_url = {e["url"]: e for e in entries}
    first = url not in state
    seen = set(state.get(url, {}).get("seen", []))
    keys = [norm_url(u) for u in urls]
    if a.all:
        picked = urls
    elif first:
        picked = urls[: a.limit]
    else:
        picked = [u for u, k in zip(urls, keys) if k not in seen]

    lines = inbox_lib.read(a.inbox)
    queued = {norm_url(u) for _, u, _ in inbox_lib.pending(lines)}
    has_note = in_inbox = 0
    new = []
    for u in picked:
        k = norm_url(u)
        if k in sources:
            has_note += 1
        elif k in queued:
            in_inbox += 1
        else:
            queued.add(k)
            new.append(by_url[u])
    flagged = [e for e in new if e["availability"] in GATED]
    if a.skip_flagged and flagged:  # 只排除 availability 明确受限的；记进排除文件而不是丢掉
        inbox_lib.park(a.inbox, [(e["url"], e["availability"], e["title"]) for e in flagged])
        new = [e for e in new if e not in flagged]
    if new:
        add_to_inbox(a.inbox, new)
    state[url] = {"title": title, "seen": sorted(seen | set(keys)), "updated": date.today().isoformat()}
    held = len(urls) - len(picked) if first and not a.all else 0
    print(f"{title}：清单 {len(urls)} 条，新增 {len(new)}，已有笔记 {has_note}，已在收件箱 {in_inbox}"
          + (f"，首次导入未加入 {held} 条（要全部导入加 --all）" if held else ""))
    if flagged:
        names = "；".join(f"{e['title'][:40] or e['url']}（{e['availability']}）" for e in flagged[:5]) + ("…" if len(flagged) > 5 else "")
        if a.skip_flagged:
            print(f"  已排除 {len(flagged)} 条疑似会员专属 → {inbox_lib.skipped_path(a.inbox)}：{names}")
        else:
            print(f"  ⚠️ 其中 {len(flagged)} 条疑似会员专属，已照常加入收件箱，处理时大概率失败：{names}\n"
                  f"     不想处理：v2o skip --flagged（或 v2o skip <链接>）；以后导入时直接排除：加 --skip-flagged")
    return len(new)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inbox")
    ap.add_argument("root")
    ap.add_argument("url", nargs="?")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--skip-flagged", action="store_true")
    a = ap.parse_args()
    if a.limit < 0:
        print("--limit 不能为负数", file=sys.stderr); sys.exit(2)

    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    roster = read_roster()
    targets = [a.url] if a.url else roster
    if not targets:
        print(f"名录里还没有博主：{CREATORS}。在里面加一行，或运行：v2o -s '<合集链接>'"); return
    sources = known_sources(a.root)
    total, failed = 0, 0
    for url in targets:
        try:
            total += update_one(url, state, a, sources)
            if url not in roster:
                add_to_roster(url, state[url]["title"])
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            failed += 1
            print(f"✗ {url}：{e}", file=sys.stderr)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(STATE + ".tmp", STATE)
    print(f"共新增 {total} 条到收件箱" + ("，运行 v2o inbox 开始处理" if total else ""))
    sys.exit(4 if failed else 0)  # exit: 0,4


if __name__ == "__main__":
    main()
