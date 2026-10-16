#!/usr/bin/env python3
"""GitHub 仓库 → 工作目录（确定性）：浅克隆 + 代码地图 + ctx.json

用法: r2o_fetch.py <github URL> [--focus "关注点"] [--refresh]
支持: https://github.com/owner/repo[/tree/<branch>/<子目录>]
输出: stdout 最后一行是工作目录。缓存在 $V2O_CACHE/github-owner-repo/，不加 --refresh 不重新克隆。
退出码: 0 成功 / 2 链接不对 / 4 克隆失败
"""
import argparse, collections, json, os, re, shutil, subprocess, sys
from datetime import date

CACHE = os.path.expanduser(os.environ.get("V2O_CACHE", "~/.cache/v2o"))
SKIP_DIRS = {".git", "node_modules", "vendor", "third_party", "3rdparty", "dist", "build", "out",
             "target", ".venv", "venv", "__pycache__", ".next", ".cache", "coverage", "site-packages",
             ".idea", ".vscode", "deps", "external"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".mp4", ".mp3", ".wav", ".pdf",
            ".zip", ".gz", ".tar", ".bin", ".gguf", ".safetensors", ".pt", ".onnx", ".lock", ".min.js",
            ".map", ".woff", ".woff2", ".ttf", ".otf", ".so", ".dylib", ".a", ".o", ".exe", ".jar"}
MANIFESTS = ["package.json", "pyproject.toml", "setup.py", "requirements.txt", "Cargo.toml", "go.mod",
             "CMakeLists.txt", "Makefile", "Dockerfile", "docker-compose.yml", "compose.yaml",
             "pom.xml", "build.gradle", "Gemfile", "composer.json", "deno.json", "Package.swift"]
ENTRY_RE = re.compile(r"^(main|index|app|cli|server|__main__|run|start|cmd)\.\w+$", re.I)
SYM_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:pub\s+)?(?:def|class|function|func|fn|struct|interface|impl|enum|trait|module\.exports)\b"
    r"|^\s*(?:export\s+)?const\s+\w+\s*=\s*(?:async\s*)?\(")


def log(*a):
    print("[r2o-fetch]", *a, file=sys.stderr)


def parse(url):
    m = re.match(r"https?://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/tree/([^/]+)(?:/(.*))?)?/?(?:[?#].*)?$", url)
    if not m:
        return None
    return m[1], m[2], m[3], (m[4] or "").strip("/")


def git(*args, cwd=None):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        log(" ".join(args), "\n", r.stderr.strip()[-600:])
        sys.exit(4)
    return r.stdout.strip()


def walk(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            p = os.path.join(d, f)
            if any(f.lower().endswith(e) for e in SKIP_EXT) or os.path.islink(p):
                continue
            yield os.path.relpath(p, root)


def count_lines(p):
    try:
        with open(p, "rb") as fh:
            head = fh.read(8192)
            if b"\0" in head:
                return None  # 二进制
            return head.count(b"\n") + sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(1 << 20), b""))
    except OSError:
        return None


def build_map(src, scope, focus):
    base = os.path.join(src, scope) if scope else src
    files = {}
    for rel in walk(base):
        rel_full = os.path.join(scope, rel) if scope else rel
        n = count_lines(os.path.join(src, rel_full))
        if n is not None:
            files[rel_full] = n
    by_ext = collections.Counter()
    for f, n in files.items():
        by_ext[os.path.splitext(f)[1] or "(无扩展名)"] += n
    total = sum(files.values())

    out = [f"# 代码地图（{len(files)} 个文本文件，{total} 行）", ""]
    out.append("## 语言构成（按行数）")
    for ext, n in by_ext.most_common(10):
        out.append(f"- {ext}: {n} 行 ({n * 100 // max(total, 1)}%)")

    out += ["", "## 目录结构（文件数 / 行数，最多 3 层）"]
    dirs = collections.defaultdict(lambda: [0, 0])
    for f, n in files.items():
        parts = f.split("/")[:-1]
        for i in range(1, min(len(parts), 3) + 1):
            k = "/".join(parts[:i])
            dirs[k][0] += 1; dirs[k][1] += n
    for k in sorted(dirs):
        depth = k.count("/")
        out.append(f"{'  ' * depth}- {k.split('/')[-1]}/  ({dirs[k][0]} 文件, {dirs[k][1]} 行)")
    root_files = [f for f in files if "/" not in f.removeprefix(scope + "/" if scope else "")]
    out.append("- （根目录文件）" + "、".join(sorted(os.path.basename(f) for f in root_files)[:30]))

    out += ["", "## 关键文件"]
    for f in sorted(files):
        b = os.path.basename(f)
        if b in MANIFESTS or ENTRY_RE.match(b) or re.match(r"(readme|architecture|design|contributing)", b, re.I):
            out.append(f"- {f} ({files[f]} 行)")

    # 符号索引：优先最大的源码文件 + 命中关注点的文件
    code = [f for f in files if os.path.splitext(f)[1] in
            {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".hpp",
             ".java", ".kt", ".swift", ".rb", ".php", ".cs", ".m", ".mm", ".lua", ".sh", ".mjs", ".cjs"}]
    hits = set()
    if focus and shutil.which("rg"):
        words = [w for w in re.split(r"[\s,，、/]+", focus) if len(w) >= 2]
        for w in words[:6]:
            r = subprocess.run(["rg", "-l", "-i", "-F", w, base], capture_output=True, text=True)
            hits |= {os.path.relpath(p, src) for p in r.stdout.split()}
    ranked = sorted(code, key=lambda f: (f not in hits, -files[f]))[:60]
    out += ["", f"## 符号索引（{len(ranked)} 个文件：关注点命中优先，其余按大小）"]
    for f in ranked:
        syms = []
        try:
            for i, line in enumerate(open(os.path.join(src, f), encoding="utf-8", errors="ignore"), 1):
                if SYM_RE.match(line):
                    syms.append(f"  - L{i}: {line.strip()[:100]}")
                    if len(syms) >= 25:
                        syms.append("  - …"); break
        except OSError:
            continue
        mark = " ★关注点命中" if f in hits else ""
        out.append(f"- **{f}** ({files[f]} 行){mark}")
        out += syms
    return "\n".join(out) + "\n", files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url"); ap.add_argument("--focus", default=""); ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    p = parse(a.url)
    if not p:
        log("不是 GitHub 仓库链接:", a.url); sys.exit(2)
    owner, repo, branch, scope = p
    work = os.path.join(CACHE, f"github-{owner}-{repo}" + (f"-{branch}" if branch else ""))
    src = os.path.join(work, "src")
    os.makedirs(work, exist_ok=True)
    if a.refresh and os.path.isdir(src):
        shutil.rmtree(src)
    if not os.path.isdir(os.path.join(src, ".git")):
        log(f"克隆 {owner}/{repo} …")
        cmd = ["clone", "--depth", "1", "--single-branch", "--filter=blob:limit=2m"]
        if branch:
            cmd += ["--branch", branch]
        git(*cmd, f"https://github.com/{owner}/{repo}.git", src)
    else:
        log("命中缓存:", src)
    sha = git("rev-parse", "HEAD", cwd=src)
    br = branch or git("rev-parse", "--abbrev-ref", "HEAD", cwd=src)
    when = git("log", "-1", "--format=%cs", cwd=src)
    if scope and not os.path.isdir(os.path.join(src, scope)):
        log("子目录不存在:", scope); sys.exit(2)

    repomap, files = build_map(src, scope, a.focus)
    open(f"{work}/repomap.md", "w", encoding="utf-8").write(repomap)
    readme = next((f for f in sorted(files) if re.match(r"readme", os.path.basename(f), re.I)
                   and f.count("/") == (scope.count("/") + 1 if scope else 0)), None)

    today = date.today().isoformat()
    ctx = {
        "kind": "repo", "url": a.url, "owner": owner, "repo": repo, "branch": br, "scope": scope,
        "commit": sha, "commit_short": sha[:7], "commit_date": when,
        "src": src, "work": work, "readme": readme, "files": len(files), "lines": sum(files.values()),
        "code_link": f"https://github.com/{owner}/{repo}/blob/{sha}/{{path}}#L{{start}}{{end}}",
        "focus": a.focus, "today": today,
        "overview_name": f"{today} {repo}{(' ' + scope.split('/')[-1]) if scope else ''} 源码解读",
        "module_prefix": f"{repo} · ",
    }
    os.makedirs(f"{work}/out/modules", exist_ok=True)
    json.dump(ctx, open(f"{work}/ctx.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(work)


if __name__ == "__main__":
    main()
