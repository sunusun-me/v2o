#!/usr/bin/env python3
"""v2o publish：把本机技能目录的内容同步到 GitHub 上的 v2o 仓库（只在你运行时执行，不常驻后台）

流程（任何一步失败都停下，不会留下半成品）：
  1. 在临时目录克隆 GitHub 上的 v2o（不碰你本机的技能目录，也不碰 ~/.agents 这个大仓库）
  2. 把技能目录的内容复制进去（跳过 .git / __pycache__ / .DS_Store / *.pyc 等）
  3. 列出改动；没有改动就结束
  4. 扫描「新增的行」里有没有本机路径、密钥、cookie，扫到就停
  5. 在这份将要发布的副本里跑全部 tests/test_*.py，有一个不过就停
  6. 让你确认（输入 y），然后提交并普通推送——脚本里没有任何强推的写法；
     远端有你没有的新提交时推送会被拒绝，只会提示，不会覆盖
  7. 删除临时目录

用法: v2o publish [-m "提交说明"] [--dry-run] [--yes] [--prune] [--keep]
  -m        提交说明；不写就自动生成（列出改动的文件名）
  --dry-run 做到第 5 步（含测试）为止，不提交、不推送
  --yes     跳过确认提问（没有终端时必须加，比如在脚本里调用）
  --prune   本地已经删掉的文件，也从 GitHub 上删掉（默认只提示，不删）
  --keep    结束后保留临时目录，方便排查
环境变量: V2O_PUBLISH_REPO（默认 https://github.com/sunusun-me/v2o）、V2O_PUBLISH_BRANCH（默认 main）、
          V2O_PUBLISH_EXCLUDE（额外要跳过的文件或目录名，逗号分隔）
退出码: 0 成功（含没有改动、--dry-run 通过） / 1 失败（扫描命中、测试失败、推送被拒绝、没有确认等） / 2 参数错误
"""
import filecmp, os, re, shutil, subprocess, sys, tempfile

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.environ.get("V2O_PUBLISH_REPO", "https://github.com/sunusun-me/v2o")
BRANCH = os.environ.get("V2O_PUBLISH_BRANCH", "main")
SKIP = {".git", "__pycache__", ".DS_Store", ".pytest_cache", "node_modules", ".venv"} | \
    {x.strip() for x in os.environ.get("V2O_PUBLISH_EXCLUDE", "").split(",") if x.strip()}
# 只扫「新增的行」：本机路径、密钥、cookie、Bearer 令牌、写死的 api key
# 用片段拼接，避免这段源码自己被自己的规则命中
_P = ["/" + "Users/[^/\\s]+/", "/" + "home/[^/\\s]+/", "s" + "k-[A-Za-z0-9]{10,}", "SESS" + "DATA=[^<\\s]",
      "Bear" + "er [A-Za-z0-9]{10,}", "api[_-]?" + "key\\s*=\\s*['\\\"][^'\\\"]{8,}"]
SCAN = re.compile(r"^\+(?!\+\+).*(" + "|".join(_P) + ")", re.I)
TEST_TIMEOUT = 900


def say(*a):
    print("[publish]", *a)


def run(cmd, cwd=None, check=True, **kw):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **kw)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])} 失败（退出码 {p.returncode}）：{(p.stderr or p.stdout).strip()[-600:]}")
    return p


def skipped(name):
    return name in SKIP or name.endswith(".pyc")


def local_files():
    out = []
    for d, dirs, files in os.walk(SKILL):
        dirs[:] = [x for x in dirs if x != ".git"]  # 远端残留的 __pycache__/.pyc 也要能被 --prune 找到
        for f in files:
            if not skipped(f):
                out.append(os.path.relpath(os.path.join(d, f), SKILL))
    return out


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
    return sorted(gone)


def run_tests(dst):
    tests = sorted(f for f in os.listdir(f"{dst}/tests") if re.fullmatch(r"test_.*\.py", f)) if os.path.isdir(f"{dst}/tests") else []
    if not tests:
        say("没有找到 tests/test_*.py，拒绝发布（没有测试就没有「测试通过」这个保护）")
        return False
    bad = []
    for t in tests:
        try:
            ok = subprocess.run([sys.executable, "-I", f"tests/{t}"], cwd=dst, capture_output=True, text=True,
                                timeout=TEST_TIMEOUT).returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        say(("OK   " if ok else "FAIL ") + t)
        if not ok:
            bad.append(t)
    if bad:
        say(f"{len(bad)} 个测试文件没通过，不发布。单独运行看详情：python3 -I tests/{bad[0]}")
    return not bad


def confirm(a):
    if a["yes"]:
        return True
    if not sys.stdin.isatty():
        say("当前没有终端可以确认；确认无误后加 --yes 再运行")
        return False
    return input(f"[publish] 提交并推送到 {REPO} 的 {BRANCH}？输入 y 继续 [y/N] ").strip().lower() == "y"


def parse(argv):
    a = {"msg": None, "dry": False, "yes": False, "prune": False, "keep": False, "allow-binary": False}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "-m" and i + 1 < len(argv):
            a["msg"] = argv[i + 1]; i += 1
        elif x in ("--dry-run", "--yes", "--prune", "--keep", "--allow-binary"):
            a[{"--dry-run": "dry"}.get(x, x[2:])] = True
        else:
            return None
        i += 1
    return a


def publish(a, tmp):
    dst = f"{tmp}/repo"
    say(f"克隆 {REPO}（{BRANCH}）…")
    run(["git", "clone", "-q", "--branch", BRANCH, REPO, dst])
    gone = sync_files(dst)
    if a["prune"]:
        for rel in gone:
            os.remove(os.path.join(dst, rel))
    run(["git", "add", "-A"], cwd=dst)
    changed = [l for l in run(["git", "status", "--porcelain"], cwd=dst).stdout.splitlines() if l.strip()]
    if gone and not a["prune"]:
        say(f"GitHub 上有、本地已经没有的文件 {len(gone)} 个（没有删，要删加 --prune）：{', '.join(gone[:5])}" + ("…" if len(gone) > 5 else ""))
    if not changed:
        say("没有需要发布的改动，GitHub 已经是最新。")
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
    hits = [l for l in run(["git", "diff", "--cached"], cwd=dst).stdout.splitlines() if SCAN.search(l)]
    if hits:
        say("新增内容里扫到疑似本机路径 / 密钥 / cookie，不发布：")
        for l in hits[:8]:
            print("   ", l[:160])
        return False
    say("敏感信息扫描：通过")
    if not run_tests(dst):
        return False
    if a["dry"]:
        say("--dry-run：到此为止，没有提交也没有推送。")
        return True
    if not confirm(a):
        say("没有确认，已取消，GitHub 没有任何变化。")
        return False
    names = [l[3:].strip() for l in changed]
    msg = a["msg"] or f"video-to-obsidian：同步本地改动（{len(names)} 个文件：{', '.join(names[:4])}{'…' if len(names) > 4 else ''}）"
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
