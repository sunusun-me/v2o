#!/usr/bin/env python3
"""v2o 去重：按链接或标题（含原标题 aliases）查找已有笔记，视频和 GitHub 仓库都走这里

用法: v2o_dedupe.py <URL> <查重目录>
输出: 命中时打印「笔记相对路径<TAB>重复原因」，未命中不输出
退出码: 0 查重完成（无论是否命中） / 2 参数错误
GitHub 仓库和合集视频（V2O_LINK_ONLY=1）只按链接查重；取不到视频标题时也只按链接查重，不阻塞后续流程。
"""
import os, re, subprocess, sys, unicodedata
from urllib.parse import parse_qs, urlparse



def cookie_args():
    """yt-dlp 的登录参数：cookies 文件优先，其次是浏览器。"""
    path = os.path.expanduser(os.environ.get("V2O_COOKIES_FILE", ""))
    if path and os.path.exists(path):
        return ["--cookies", path]
    browser = os.environ.get("V2O_COOKIES_BROWSER", "")
    return ["--cookies-from-browser", browser] if browser else []


def norm_title(t):
    """去掉日期前缀、(2) 序号、大小写、空白和标点后比较。"""
    t = unicodedata.normalize("NFKC", str(t or "")).strip().lower()
    t = re.sub(r"^\d{4}-\d{2}-\d{2}\s+", "", t)
    t = re.sub(r"\s*\(\d+\)$", "", t)
    return "".join(c for c in t if c.isalnum())


def norm_url(u):
    p = urlparse(str(u or "").strip())
    host = p.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return "youtube:" + p.path.strip("/")
    m = re.match(r"/shorts/([\w-]+)", p.path)
    if m and host.endswith("youtube.com"):
        return "youtube:" + m[1]
    if host.endswith("youtube.com") and "v" in parse_qs(p.query):
        return "youtube:" + parse_qs(p.query)["v"][0]
    m = re.search(r"/video/(BV\w+|av\d+)", p.path)
    if m and host.endswith("bilibili.com"):
        return "bilibili:" + m[1]
    return f"{host}{p.path.rstrip('/').removesuffix('.git')}"


def read_meta(path):
    with open(path, encoding="utf-8", errors="ignore") as f:
        text = f.read(4096)
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    head = m[1] if m else ""
    field = lambda k: (re.search(rf'^{k}:\s*"?(.*?)"?\s*$', head, re.M) or [None, ""])[1]
    aliases = re.search(r"^aliases:\s*\[(.*)\]\s*$", head, re.M)
    names = [field("title")] + (re.findall(r'"([^"]*)"', aliases[1]) if aliases else [])
    return field("source"), names


def find_duplicate(vault, url="", titles=(), skip=()):
    """返回 (笔记相对路径, 重复原因)；未命中返回 None。skip 里的绝对路径不参与比较。"""
    want_url = norm_url(url) if url else ""
    want = {norm_title(t): t for t in titles if norm_title(t)}
    skipped = {os.path.abspath(p) for p in skip}
    by_title = None
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "_v2o"]  # _v2o：v2o 自己的报告
        for f in sorted(files):
            path = os.path.join(root, f)
            if not f.endswith(".md") or os.path.abspath(path) in skipped:
                continue
            source, names = read_meta(path)
            rel = os.path.relpath(path, vault)
            if want_url and source and norm_url(source) == want_url:
                return rel, "相同链接"
            if by_title is None:
                for n in [f[:-3]] + names:
                    if norm_title(n) in want:
                        by_title = rel, f"相同标题：{want[norm_title(n)]}"
                        break
    return by_title


def fetch_title(url):
    cmd = ["yt-dlp", "--skip-download", "--no-warnings", "--print", "title", url] + cookie_args()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr); sys.exit(2)
    url, vault = sys.argv[1:]
    hit = find_duplicate(vault, url=url)
    if not hit and "github.com/" not in url and not os.environ.get("V2O_LINK_ONLY"):
        hit = find_duplicate(vault, titles=[fetch_title(url)])
    if hit:
        print(f"{hit[0]}\t{hit[1]}")


if __name__ == "__main__":
    main()
