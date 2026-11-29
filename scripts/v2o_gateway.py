#!/usr/bin/env python3
"""hy4 网关（new-api）存活检查与拉起

用法:
  v2o_gateway.py status   在线退出 0；离线退出 6，并打印怎么启动
  v2o_gateway.py start    已在线就什么也不做；否则用 detached-run 在独立 tmux 会话里拉起，等它上线
                          （要比 Claude 会话活得久，请在 Terminal.app 里运行 `v2o gateway start`）

「在线」只看进程能不能连上：连不上或超时算离线；只要有 HTTP 响应（哪怕 401/404/5xx）就算在线，
5xx、限流、鉴权这些由 v2o_llm.py 按原有退出码分流。

配置（环境变量，可写进 ~/.config/v2o/config.sh）:
  V2O_LLM_BASE      默认 http://127.0.0.1:3002/v1；端口从这里取
  V2O_GATEWAY_DIR   new-api 所在目录，默认 ~/Documents/Project/new-api（里面有 ./new-api 可执行文件）
  V2O_GATEWAY_JOB   detached-run 的任务名，默认 new-api
  V2O_DETACHED_RUN  默认 ~/.agents/bin/detached-run
"""
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("V2O_LLM_BASE", "http://127.0.0.1:3002/v1").rstrip("/")
DIR = os.path.expanduser(os.environ.get("V2O_GATEWAY_DIR", "~/Documents/Project/new-api"))
JOB = os.environ.get("V2O_GATEWAY_JOB", "new-api")
DR = os.path.expanduser(os.environ.get("V2O_DETACHED_RUN", "~/.agents/bin/detached-run"))
START_HINT = "在 Terminal.app 里运行 `v2o gateway start` 拉起网关"


def root(base=BASE):
    u = urllib.parse.urlsplit(base)
    return f"{u.scheme}://{u.netloc}"


def alive(base=BASE, timeout=5.0):
    """能连上就算在线（返回 True）；连不上、超时返回 False。"""
    try:
        urllib.request.urlopen(f"{root(base)}/api/status", timeout=timeout).close()
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def status():
    if alive():
        print(f"网关：在线（{root()}）")
        return 0
    print(f"网关：离线（{root()} 连不上）；{START_HINT}")
    return 6


def start(wait=30):
    if alive():
        print(f"网关已在线（{root()}），不用启动")
        return 0
    exe = os.path.join(DIR, "new-api")
    if not os.access(exe, os.X_OK):
        print(f"找不到网关程序 {exe}；在 ~/.config/v2o/config.sh 设 V2O_GATEWAY_DIR", file=sys.stderr)
        return 7
    if not os.access(DR, os.X_OK):
        print(f"找不到 detached-run（{DR}）；设 V2O_DETACHED_RUN", file=sys.stderr)
        return 7
    port = urllib.parse.urlsplit(BASE).port or 3002
    p = subprocess.run([DR, "start", JOB, "--cwd", DIR, "--", "env", f"PORT={port}", "./new-api"])
    if p.returncode != 0:
        print(f"detached-run 启动失败（退出码 {p.returncode}）；看 `{DR} status {JOB}`", file=sys.stderr)
        return 1
    for _ in range(wait):
        time.sleep(1)
        if alive(timeout=2):
            print(f"网关已上线（{root()}，detached-run 任务 {JOB}）")
            return 0
    print(f"{wait} 秒内网关没上线；看 `{DR} status {JOB}` 和 {DIR}/logs/", file=sys.stderr)
    return 6


def main():
    a = sys.argv[1:] or ["status"]
    if a[0] == "status":
        sys.exit(status())
    if a[0] == "start":
        sys.exit(start())
    print(__doc__)
    sys.exit(2)


if __name__ == "__main__":
    main()
