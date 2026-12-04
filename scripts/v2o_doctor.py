#!/usr/bin/env python3
"""v2o doctor：一次查清「跑不起来」的常见原因（M1 · C1）

用法: v2o doctor        （= python3 scripts/v2o_doctor.py）
  每项打印 ✓ / ✗ / ! 和修复提示；有致命项 ✗ 退出 1，否则退出 0（! 只是警告）。
  只读检查：不联外网、不调模型、不打印 key 内容。

检查项
  依赖     python3、yt-dlp、rg、git 必需；claude CLI 缺失只警告（只影响兜底/仓库链接）
  vault    V2O_VAULT 存在且可写（试写临时文件后删除）；V2O_INBOX 所在目录存在
  key      V2O_LLM_KEY 已设则通过；否则 V2O_LLM_KEY_FILE（默认 ~/.config/v2o/llm.key）须存在、非空、权限不宽于 600
  cookie   V2O_COOKIES_FILE 设了就必须存在
  网关     复用 v2o_gateway.check()（GET /api/status 判 new-api 形态），超时 3 秒

环境变量默认值与 bin/v2o 一致；配置只在 main() 里读取，检查函数全部显式传参，便于测试。
"""
import os
import shutil
import stat
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

REQUIRED = ("python3", "yt-dlp", "rg", "git")
HINTS = {"yt-dlp": "brew install yt-dlp", "rg": "brew install ripgrep", "git": "xcode-select --install 或 brew install git",
         "python3": "brew install python", "claude": "npm i -g @anthropic-ai/claude-code（只影响 Claude 兜底与仓库链接）"}


def check_bin(name, fatal=True, which=shutil.which):
    p = which(name)
    if p:
        return True, f"{name}: {p}", fatal
    return False, f"{name}: 未找到 → {HINTS.get(name, '请安装')}", fatal


def check_vault(vault):
    if not vault or not os.path.isdir(vault):
        return False, f"vault 不存在：{vault} → 在 ~/.config/v2o/config.sh 里设 V2O_VAULT", True
    try:
        fd, p = tempfile.mkstemp(prefix=".v2o-doctor-", dir=vault)
        os.close(fd); os.unlink(p)
    except OSError as e:
        return False, f"vault 不可写：{vault}（{e.strerror}）→ 检查目录权限 / iCloud 同步状态", True
    return True, f"vault 可写：{vault}", True


def check_inbox(inbox):
    d = os.path.dirname(inbox) or "."
    if os.path.isdir(d):
        return True, f"收件箱目录：{d}", True
    return False, f"收件箱目录不存在：{d} → mkdir -p '{d}' 或改 V2O_INBOX", True


def check_key(env_key, key_file):
    if env_key.strip():
        return True, "网关 key：来自环境变量 V2O_LLM_KEY", True
    if not os.path.isfile(key_file):
        return False, f"网关 key 文件不存在：{key_file} → 写入 key 后 chmod 600", True
    st = os.stat(key_file)
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        return False, f"网关 key 文件权限过宽（{oct(mode)}）：{key_file} → chmod 600 '{key_file}'", True
    if st.st_size == 0:
        return False, f"网关 key 文件为空：{key_file}", True
    return True, f"网关 key 文件：{key_file}（{oct(mode)}）", True


def check_cookies(cookies_file):
    if not cookies_file:
        return True, "cookie 文件：未设置（V2O_COOKIES_FILE，可选）", False
    if os.path.isfile(cookies_file):
        return True, f"cookie 文件：{cookies_file}", True
    return False, f"cookie 文件不存在：{cookies_file} → 重新导出或清空 V2O_COOKIES_FILE", True


def check_gateway(base, timeout=3.0):
    import v2o_gateway as G
    c = G.check(base, timeout=timeout)
    if c == "ok":
        return True, f"网关在线：{G.root(base)}", True
    why = G.why_down(base) if c == "foreign" else f"{G.root(base)} 连不上"
    return False, f"网关不可用：{why} → {G.START_HINT}", True


def run_checks(cfg, which=shutil.which):
    out = [check_bin(b, True, which) for b in REQUIRED]
    out.append(check_bin("claude", False, which))
    out += [check_vault(cfg["vault"]), check_inbox(cfg["inbox"]),
            check_key(cfg["key"], cfg["key_file"]), check_cookies(cfg["cookies"]),
            check_gateway(cfg["base"], cfg.get("timeout", 3.0))]
    return out


def config(env):
    home = env.get("HOME", os.path.expanduser("~"))
    vault = env.get("V2O_VAULT") or f"{home}/Documents/Obsidian"
    return {"vault": vault,
            "inbox": env.get("V2O_INBOX") or f"{vault}/_inbox/videos.md",
            "key": env.get("V2O_LLM_KEY", ""),
            "key_file": os.path.expanduser(env.get("V2O_LLM_KEY_FILE") or f"{home}/.config/v2o/llm.key"),
            "cookies": env.get("V2O_COOKIES_FILE", ""),
            "base": env.get("V2O_LLM_BASE", "http://127.0.0.1:3002/v1").rstrip("/")}


def main():
    res = run_checks(config(dict(os.environ)))
    bad = 0
    for ok, msg, fatal in res:
        mark = "✓" if ok else ("✗" if fatal else "!")
        bad += (not ok) and fatal
        print(f"{mark} {msg}")
    print(f"\n{'全部通过' if not bad else f'{bad} 项需要处理'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())  # exit: 0,1
