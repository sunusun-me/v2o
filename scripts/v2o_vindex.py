#!/usr/bin/env python3
"""vault 链接索引的唯一真源（C4，roadmap #14）：笔记名 + frontmatter aliases + channel。

fetch 阶段为每个工作目录生成一次：
  W/vault_index.json  [{"name", "aliases", "channel", "mtime"}]，按 mtime 从新到旧
  W/vault_index.txt   给 Claude 兜底 Grep 用：每行一个笔记名；别名另起一行写「别名 ⇒ 笔记名」
hy4 任务卡（v2o_llm.channel_notes）、Claude 兜底（v2o_run.prep_claude）、finalize（align_links）都从这里取，
口径一致。扫描范围：vault 下所有 .md，跳过以 . 开头的目录（.obsidian / .trash 等）。只读 vault。
"""
import json, os, re

HEAD_BYTES = 8192  # frontmatter 只读文件开头，vault 再大也只是每篇 8KB


def _unq(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
    return s.strip()


def frontmatter_fields(text):
    """从笔记开头取 aliases 与 channel（不依赖 yaml 库；只认常见写法）。→ (aliases, channel)"""
    if not text.startswith("---"):
        return [], ""
    end = text.find("\n---", 3)
    fm = text[3:end] if end > 0 else ""
    aliases, channel, cur = [], "", None
    for line in fm.split("\n"):
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if m:
            key, val = m[1].lower(), m[2].strip()
            cur = key
            if key in ("aliases", "alias"):
                if val.startswith("[") and val.endswith("]"):
                    aliases += [_unq(x) for x in val[1:-1].split(",")]
                elif val:
                    aliases.append(_unq(val))
            elif key == "channel":
                channel = _unq(val)
            continue
        m = re.match(r"^\s+-\s+(.*)$", line)
        if m and cur in ("aliases", "alias"):
            aliases.append(_unq(m[1]))
    return [a for a in dict.fromkeys(aliases) if a], channel


def scan(vault):
    """→ [{"name","aliases","channel","mtime"}]，按 mtime 从新到旧；vault 不可读时返回 []。"""
    if not vault or not os.path.isdir(vault):
        return []
    out, seen = [], set()
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "_v2o"]  # _v2o：v2o 自己的报告，不当笔记
        for f in files:
            if not f.endswith(".md"):
                continue
            p = os.path.join(root, f)
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    head = fh.read(HEAD_BYTES)
                mt = os.path.getmtime(p)
            except OSError:
                continue
            name = f[:-3]
            if name in seen:  # 不同子目录同名笔记：Obsidian 双链按名解析，只记一次
                continue
            seen.add(name)
            al, ch = frontmatter_fields(head)
            out.append({"name": name, "aliases": al, "channel": ch, "mtime": mt})
    out.sort(key=lambda e: (-e["mtime"], e["name"]))
    return out


def write(W, vault):
    """扫描一次 vault，写 W/vault_index.json 与 W/vault_index.txt。→ 条目列表"""
    idx = scan(vault)
    for fn, data in (("vault_index.json", json.dumps(idx, ensure_ascii=False)),
                     ("vault_index.txt", to_txt(idx))):
        tmp = f"{W}/{fn}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, f"{W}/{fn}")
    return idx


def to_txt(idx):
    names = sorted(e["name"] for e in idx)
    alias = sorted(f"{a} ⇒ {e['name']}" for e in idx for a in e["aliases"] if a != e["name"])
    return "\n".join(names + alias) + "\n"


def load(W=None, vault=None):
    """优先读 W/vault_index.json（fetch 时生成的同一份）；没有就现场扫 vault。"""
    if W:
        try:
            with open(f"{W}/vault_index.json", encoding="utf-8") as fh:
                idx = json.load(fh)
            if isinstance(idx, list):
                return idx
        except (OSError, ValueError):
            pass
    return scan(vault)


def alias_map(idx):
    """→ {别名: 笔记名}；别名与某篇笔记名相同时让位给笔记名。"""
    names = {e["name"] for e in idx}
    m = {}
    for e in idx:
        for a in e.get("aliases") or []:
            if a not in names:
                m.setdefault(a, e["name"])
    return m
