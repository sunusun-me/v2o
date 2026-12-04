#!/usr/bin/env python3
"""v2o publish：把本机技能目录的内容同步到 GitHub 上的 v2o 仓库（只在你运行时执行，不常驻后台）

流程（任何一步失败都停下，不会留下半成品）：
  0. 技能目录在某个 git 仓库里、且白名单内有未提交的改动 → 列出来并停下（可能是别的会话改到一半；--allow-dirty 才继续）
  1. 在临时目录克隆 GitHub 上的 v2o（不碰你本机的技能目录，也不碰 ~/.agents 这个大仓库）
  2. 远端比「上次由本机发布」时多了别处的提交 → 列出来并停下（不然本机旧内容会悄悄覆盖它们；外部评审 #6）
  3. 按白名单复制：bin/ scripts/ tests/ references/ docs/ 下的文件 + 根目录 *.md、LICENSE 和 .gitignore；
     跳过以 . 开头的路径、__pycache__、*.pyc；遇到符号链接直接停（外部评审 #2）
  4. 列出改动；没有改动就结束
  5. 改动里有二进制文件就停；扫描「新增的行」（不带颜色、逐行解析 diff）里的本机路径、密钥、cookie（外部评审 #1）
  6. 在这份将要发布的副本里跑全部 tests/test_*.py：每个文件都要有用例真正执行（Ran N>0 且不是全部跳过）（外部评审 #8）
  7. 让你确认（输入 y），然后提交并普通推送——脚本里没有任何强推的写法
  8. 记下这次发布后的远端版本和发布过的文件清单（~/.config/v2o/published.json），删除临时目录

用法: v2o publish [-m "提交说明"] [--dry-run] [--yes] [--prune] [--keep]
  -m        提交说明；不写就自动生成（列出改动的文件名）
  --dry-run 做到第 5 步（含测试）为止，不提交、不推送
  --yes     跳过确认提问（没有终端时必须加，比如在脚本里调用）
  --prune   上次由本机发布过、如今本机已删掉的文件，也从 GitHub 上删掉（远端独有的文件从不删；残留的 pyc 总可以删）
  --accept-remote  远端有别处的新提交时仍然继续（会用本机内容覆盖同名文件；先把那些改动同步回本机更好）
  --allow-dirty    技能目录有未提交的改动时仍然发布（会把工作区当前内容原样发出去）
  --keep    结束后保留临时目录，方便排查
环境变量: V2O_PUBLISH_REPO（默认 https://github.com/sunusun-me/v2o）、V2O_PUBLISH_BRANCH（默认 main）、
          V2O_PUBLISH_EXCLUDE（额外要跳过的文件或目录名，逗号分隔）、V2O_PUBLISH_STATE（默认 ~/.config/v2o/published.json）
退出码: 0 成功（含没有改动、--dry-run 通过） / 1 失败（扫描命中、测试失败、推送被拒绝、没有确认等） / 2 参数错误
"""
import filecmp, json, os, re, shutil, subprocess, sys, tempfile

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.environ.get("V2O_PUBLISH_REPO", "https://github.com/sunusun-me/v2o")
BRANCH = os.environ.get("V2O_PUBLISH_BRANCH", "main")
SKIP = {".git", "__pycache__", ".DS_Store", ".pytest_cache", "node_modules", ".venv"} | \
    {x.strip() for x in os.environ.get("V2O_PUBLISH_EXCLUDE", "").split(",") if x.strip()}
STATE = os.path.expanduser(os.environ.get("V2O_PUBLISH_STATE", "~/.config/v2o/published.json"))
ALLOW_DIRS = ("bin", "scripts", "tests", "references", "docs")
# 扫「新增的行」：本机路径、各家密钥的通用形态、cookie、私钥、Bearer、写死的 api key（外部评审 #1）
# 用片段拼接，避免这段源码自己被自己的规则命中
_P = ["/" + "Users/[^/\\s]+/", "/" + "home/[^/\\s]+/", "s" + "k-[\\w-]{16,}", "gh" + "[pousr]_[A-Za-z0-9]{20,}",
      "github" + "_pat_[A-Za-z0-9_]{20,}", "AK" + "IA[0-9A-Z]{16}", "AI" + "za[0-9A-Za-z_-]{30,}",
      "ey" + "J[A-Za-z0-9_-]{10,}\\.ey" + "J[A-Za-z0-9_-]{10,}", "BEGIN [A-Z ]*PRIV" + "ATE KEY",
      "SESS" + "DATA=[^<\\s]", "Bear" + "er [A-Za-z0-9._-]{10,}", "api[_-]?" + "key\\s*=\\s*['\\\"][^'\\\"]{8,}",
      "^\\S+\\t(?:TRUE|FALSE)\\t\\S*\\t(?:TRUE|FALSE)\\t\\d+\\t\\S+\\t\\S+"]  # 最后一条：Netscape cookies.txt 行
SCAN = re.compile("|".join(_P), re.I)
TEST_TIMEOUT = 900


def say(*a):
    print("[publish]", *a)


def run(cmd, cwd=None, check=True, **kw):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **kw)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])} 失败（退出码 {p.returncode}）：{(p.stderr or p.stdout).strip()[-600:]}")
    return p


def skipped(name):
    # 本机备份（x.bak、x.bak-20261201、x.orig、x~）永不发布
    return (name in SKIP or name.endswith(".pyc")
            or re.search(r"\.(bak|orig)(-[\w.-]*)?$|~$", name) is not None)


def allowed(rel):
    parts = rel.split(os.sep)
    if any(x.startswith(".") for x in parts) and rel != ".gitignore":
        return False
    if any(skipped(x) for x in parts):
        return False
    return (len(parts) == 1 and (rel.endswith(".md") or rel in (".gitignore", "LICENSE"))) or parts[0] in ALLOW_DIRS


def local_files():
    """白名单内的文件；遇到符号链接抛错（复制会带出链接目标的内容）。"""
    out, links = [], []
    for d, dirs, files in os.walk(SKILL):
        dirs[:] = [x for x in dirs if x != ".git"]
        for f in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            full = os.path.join(d, f)
            rel = os.path.relpath(full, SKILL)
            if not allowed(rel):
                continue
            if os.path.islink(full):
                links.append(rel)
            else:
                out.append(rel)
    if links:
        raise RuntimeError("技能目录里有符号链接，不发布（会把链接目标的内容带出去）：" + "、".join(links[:5]))
    return out


def dirty_files():
    """技能目录所在 git 仓库里，白名单内未提交（含未跟踪）的文件；不在 git 仓库里时返回空。"""
    top = run(["git", "-C", SKILL, "rev-parse", "--show-toplevel"], check=False)
    if top.returncode != 0:
        return []
    root = os.path.realpath(top.stdout.strip())
    out = run(["git", "-C", SKILL, "status", "--porcelain", "-z", "--untracked-files=all", "--", "."]).stdout.split("\0")
    skill, res, i = os.path.realpath(SKILL), [], 0
    while i < len(out):
        e = out[i]; i += 1
        if len(e) < 4:
            continue
        if e[0] in "RC":  # 改名 / 复制：后面还跟着原路径
            i += 1
        rel = os.path.relpath(os.path.join(root, e[3:]), skill)
        if not rel.startswith("..") and allowed(rel):
            res.append(f"{e[:2]} {rel}")
    return res


def junk(rel):
    return rel.endswith(".pyc") or "__pycache__" in rel.split("/")


def load_state():
    try:
        return json.load(open(STATE, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(dst, files):
    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        head = run(["git", "rev-parse", "HEAD"], cwd=dst).stdout.strip()
        with open(STATE + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"repo": REPO, "branch": BRANCH, "sha": head, "files": sorted(files)}, f, ensure_ascii=False)
        os.replace(STATE + ".tmp", STATE)
    except (OSError, RuntimeError) as e:
        say("记录发布状态失败（下次会当作第一次发布）：", e)


def sync_files(dst):
    """把技能目录复制进 dst；返回「GitHub 上有、本地已经没有」的文件。"""
    mine = set(local_files())
    for rel in mine:
        src, to = os.path.join(SKILL, rel), os.path.join(dst, rel)
        if os.path.exists(to) and filecmp.cmp(src, to, shallow=False):
            continue
        os.makedirs(os.path.dirname(to), exist_ok=True)
        shutil.copy2(src, to)
    gone = []
    for d, dirs, files in os.walk(dst):
        dirs[:] = [x for x in dirs if x != ".git"]  # 远端残留的 __pycache__/.pyc 也要能被 --prune 找到
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), dst)
            if rel not in mine:
                gone.append(rel)
    return sorted(gone), mine


def run_tests(dst):
    tests = sorted(f for f in os.listdir(f"{dst}/tests") if re.fullmatch(r"test_.*\.py", f)) if os.path.isdir(f"{dst}/tests") else []
    if not tests:
        say("没有找到 tests/test_*.py，拒绝发布（没有测试就没有「测试通过」这个保护）")
        return False
    bad, total = [], 0
    for t in tests:
        why = ""
        try:
            # 测试要在「出厂默认」下跑：去掉本机 config.sh 导出的 V2O_* 开关，否则本机配置（如 V2O_LLM_EXTEND_ROLE）会污染断言
            # C3 测试密封：与 tests/run_all.py 同口径，每个文件一个临时 HOME/XDG_*，不读写本机真实状态
            clean = {k: v for k, v in os.environ.items() if not k.startswith(("V2O_", "XDG_"))}
            with tempfile.TemporaryDirectory(prefix="v2o-pub-home-") as h:
                clean.update(HOME=h, PYTHONDONTWRITEBYTECODE="1", XDG_CONFIG_HOME=f"{h}/.config",
                             XDG_CACHE_HOME=f"{h}/.cache", XDG_DATA_HOME=f"{h}/.local/share", XDG_STATE_HOME=f"{h}/.local/state")
                p = subprocess.run([sys.executable, "-I", f"tests/{t}"], cwd=dst, capture_output=True, text=True,
                                   timeout=TEST_TIMEOUT, env=clean)
            out = p.stdout + p.stderr
            m = re.findall(r"^Ran (\d+) tests? in", out, re.M)
            ran = int(m[-1]) if m else 0
            sk = re.findall(r"skipped=(\d+)", out)
            skipped_n = int(sk[-1]) if sk else 0
            if p.returncode != 0:
                why = f"退出码 {p.returncode}"
            elif not m:
                why = "没有执行任何用例（缺 unittest.main()？）"
            elif ran - skipped_n <= 0:
                why = f"{ran} 个用例全部跳过"
            total += max(0, ran - skipped_n)
        except subprocess.TimeoutExpired:
            why = "超时"
        say(("OK   " if not why else "FAIL ") + t + (f"（{why}）" if why else ""))
        if why:
            bad.append(t)
    if bad:
        say(f"{len(bad)} 个测试文件没通过，不发布。单独运行看详情：python3 -I tests/{bad[0]}")
        return 0
    say(f"测试：{len(tests)} 个文件、{total} 个用例实际执行并通过")
    return total


def confirm(a):
    if a["yes"]:
        return True
    if not sys.stdin.isatty():
        say("当前没有终端可以确认；确认无误后加 --yes 再运行")
        return False
    return input(f"[publish] 提交并推送到 {REPO} 的 {BRANCH}？输入 y 继续 [y/N] ").strip().lower() == "y"


def parse(argv):
    a = {"msg": None, "dry": False, "yes": False, "prune": False, "keep": False, "allow-binary": False, "accept-remote": False,
         "allow-dirty": False}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "-m" and i + 1 < len(argv):
            a["msg"] = argv[i + 1]; i += 1
        elif x in ("--dry-run", "--yes", "--prune", "--keep", "--allow-binary", "--accept-remote", "--allow-dirty"):
            a[{"--dry-run": "dry"}.get(x, x[2:])] = True
        else:
            return None
        i += 1
    return a


def publish(a, tmp):
    dst = f"{tmp}/repo"
    dirty = dirty_files()
    if dirty and not a["allow-dirty"]:
        say(f"技能目录有 {len(dirty)} 个未提交的改动，不发布（可能是别的会话改到一半）：")
        for l in dirty[:15]:
            print("   ", l)
        say("先提交或还原它们再发布；确认要按工作区现状发布就加 --allow-dirty。")
        return False
    say(f"克隆 {REPO}（{BRANCH}）…")
    run(["git", "clone", "-q", "--branch", BRANCH, REPO, dst])
    st = load_state()
    if st.get("repo") != REPO or st.get("branch", BRANCH) != BRANCH:
        st = {}
    head = run(["git", "rev-parse", "HEAD"], cwd=dst).stdout.strip()
    if st.get("sha") and st["sha"] != head and not a["accept-remote"]:
        known = run(["git", "cat-file", "-e", st["sha"] + "^{commit}"], cwd=dst, check=False).returncode == 0
        log = run(["git", "log", "--oneline", f"{st['sha']}..HEAD"] if known else ["git", "log", "--oneline", "-5"], cwd=dst).stdout
        say("GitHub 上有上次由本机发布之后、别处推的提交；继续会用本机内容覆盖它们，所以停下：")
        for l in log.strip().splitlines()[:10]:
            print("   ", l)
        say("先把这些改动同步回本机技能目录再发布；确认要覆盖就加 --accept-remote。")
        return False
    if not st.get("sha"):
        say("没有找到上次发布的记录（第一次用、或记录丢了）：这次不检查远端是否有别处的提交。")
    gone, mine = sync_files(dst)
    published = set(st.get("files", []))
    prunable = [g for g in gone if junk(g) or g in published]  # 远端独有、从没由本机发布过的文件从不删
    if a["prune"]:
        for rel in prunable:
            os.remove(os.path.join(dst, rel))
        gone = [g for g in gone if g not in prunable]
    run(["git", "add", "-A"], cwd=dst)
    changed = [l for l in run(["git", "status", "--porcelain"], cwd=dst).stdout.splitlines() if l.strip()]
    if gone:
        p_ = [g for g in gone if g in prunable] if not a["prune"] else []
        say(f"GitHub 上有、本地没有的文件 {len(gone)} 个（没有删）：{', '.join(gone[:5])}" + ("…" if len(gone) > 5 else "")
            + (f"；其中 {len(p_)} 个是本机发布过后删掉的，要删加 --prune" if p_ else "；远端独有的文件 --prune 也不会删"))
    if not changed:
        say("没有需要发布的改动，GitHub 已经是最新。")
        save_state(dst, mine | (published & set(gone)))
        return True
    say(f"将发布 {len(changed)} 个文件的改动：")
    for l in changed[:30]:
        print("   ", l)
    print(run(["git", "diff", "--cached", "--stat"], cwd=dst).stdout.strip().splitlines()[-1])
    # 二进制文件（.pyc 等）文本扫描看不到里面的内容，默认不让新增或修改；删除不受影响
    binaries = [l.split("\t", 2)[2] for l in run(["git", "diff", "--cached", "--numstat", "--diff-filter=AMR"], cwd=dst).stdout.splitlines()
                if l.startswith("-\t-\t")]
    if binaries and not a["allow-binary"]:
        say("要发布的改动里有二进制文件，内容无法扫描，不发布（确认安全后加 --allow-binary）：")
        for b in binaries[:8]:
            print("   ", b)
        return False
    hits = []
    diff = run(["git", "-c", "color.ui=never", "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "-U0"],
               cwd=dst).stdout
    in_hunk = False
    for l in diff.splitlines():  # 逐行解析：文件头的 +++ 不算内容，内容行以 + 开头（哪怕内容本身以 ++ 开头）
        if l.startswith("diff --git"):
            in_hunk = False
        elif l.startswith("@@"):
            in_hunk = True
        elif in_hunk and l.startswith("+") and SCAN.search(l[1:]):
            hits.append(l)
    if hits:
        say("新增内容里扫到疑似本机路径 / 密钥 / cookie，不发布：")
        for l in hits[:8]:
            print("   ", l[:160])
        return False
    say("敏感信息扫描：通过")
    n_tests = run_tests(dst)
    if not n_tests:
        return False
    if a["dry"]:
        say("--dry-run：到此为止，没有提交也没有推送。")
        return True
    if not confirm(a):
        say("没有确认，已取消，GitHub 没有任何变化。")
        return False
    names = [l[3:].strip() for l in changed]
    msg = a["msg"] or f"video-to-obsidian：同步本地改动（{len(names)} 个文件：{', '.join(names[:4])}{'…' if len(names) > 4 else ''}）"
    msg += f"\n\n测试：{n_tests} 个用例实际执行并通过"
    ident = [] if run(["git", "config", "user.email"], cwd=dst, check=False).stdout.strip() else \
        ["-c", "user.name=v2o-publish", "-c", "user.email=v2o-publish@local"]
    run(["git", *ident, "commit", "-q", "-m", msg], cwd=dst)
    p = run(["git", "push", "origin", BRANCH], cwd=dst, check=False)  # 普通推送：被拒绝就是被拒绝
    if p.returncode != 0:
        say("推送被拒绝或失败（GitHub 没有任何变化）：")
        print((p.stderr or p.stdout).strip()[-800:])
        say("如果提示 non-fast-forward / fetch first：说明 GitHub 上有你本地没有的提交，先弄清楚它们是什么，再重新运行。")
        return False
    say("已推送：" + run(["git", "log", "--oneline", "-1"], cwd=dst).stdout.strip())
    save_state(dst, mine | (published & set(gone)))
    return True


def main():
    a = parse(sys.argv[1:])
    if a is None:
        print(__doc__); sys.exit(2)
    tmp = tempfile.mkdtemp(prefix="v2o-publish-")
    try:
        ok = publish(a, tmp)
    except (RuntimeError, OSError) as e:
        say("失败：", e)
        ok = False
    finally:
        if a["keep"]:
            say("临时目录保留在", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0 if ok else 1)  # exit: 0,1


if __name__ == "__main__":
    main()
