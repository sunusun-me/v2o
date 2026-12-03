#!/usr/bin/env python3
"""v2o 学习日记摘要：把一篇 v2o 笔记压成一条 VCP 热记忆日记（末尾 Tag 行），写进 dailynote/v2o学习/。

用法：python3 v2o_digest.py <笔记.md> [--dry-run]
v2o_run 在 V2O_DIARY_DIGEST=1 且处理成功时自动调用 write()。
写入目录：V2O_DIARY_DIR（必须配置，例如 VCPToolBox/dailynote/v2o学习；未配置时不写）。
VCP 规则：Tag 只认文件末尾连续的 `Tag:` 行，单文件 ≤50 个。
"""
import os, re, sys, datetime

DIARY_DIR = os.path.expanduser(os.environ.get("V2O_DIARY_DIR", "").strip())
GENERIC_TAGS = {"视频笔记", "笔记", "video-note"}
MAX_TAGS = 12


def _frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    fm = {}
    if not m:
        return fm, text
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep:
            fm[k.strip()] = v.strip().strip('"')
    return fm, text[m.end():]


def _tags(raw):
    raw = raw.strip().strip("[]")
    return [t.strip().strip('"\'') for t in re.split(r"[,，]", raw) if t.strip()]


def _plain(s):
    s = re.sub(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]\([^)]*\)", "", s)   # 时间戳链接
    s = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), s)
    s = re.sub(r"\*\*|`", "", s)
    return re.sub(r"\s+", " ", s).strip(" -")


def build(note_path, today=None):
    text = open(note_path, encoding="utf-8").read()
    fm, body = _frontmatter(text)
    stem = os.path.splitext(os.path.basename(note_path))[0]
    title = fm.get("title") or stem
    channel = fm.get("channel", "")
    source = fm.get("source", "")
    points = []
    sec = re.search(r"^## 核心论点\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    if sec:
        points = [_plain(re.sub(r"^\d+\.\s*", "", l)) for l in sec.group(1).splitlines() if re.match(r"^\d+\.", l)]
    if not points:
        ab = re.search(r"\[!abstract\][^\n]*\n>\s*(.+)", body)
        points = [_plain(ab.group(1))] if ab else []
    points = [p for p in points if p][:3]
    tags = [t for t in _tags(fm.get("tags", "")) if t not in GENERIC_TAGS]
    if channel and channel not in tags:
        tags.append(channel)
    tags = list(dict.fromkeys(tags))[:MAX_TAGS]
    day = (today or datetime.date.today()).isoformat()
    lines = [f"[{day}] 学习：{title}" + (f"（{channel}）" if channel else "")]
    lines += [f"- {p}" for p in points] or ["- （笔记无核心论点段）"]
    lines.append(f"- 原笔记：[[{stem}]]")
    if source:
        lines.append(f"- 来源：{source}")
    lines += ["", "Tag: " + ", ".join(tags)] if tags else []
    return "\n".join(lines) + "\n", f"{day}-{stem}.md"


def write(note_path, out_dir=None):
    """成功返回写入路径；已存在则跳过返回 None。原子写入，失败只抛异常不留半截文件。"""
    content, fname = build(note_path)
    out_dir = out_dir or DIARY_DIR
    if not out_dir:
        return None  # 未配置 V2O_DIARY_DIR：不写（不猜目录）
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, re.sub(r'[\\/:*?"<>|]', "_", fname))
    if os.path.exists(dst):
        return None
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, dst)
    return dst


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(2)
    if "--dry-run" in sys.argv:
        print(build(sys.argv[1])[0], end="")
    else:
        print(write(sys.argv[1]) or "已存在，跳过")
