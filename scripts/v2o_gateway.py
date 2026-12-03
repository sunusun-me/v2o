#!/usr/bin/env python3
"""hy4 网关（new-api）存活检查与拉起

用法:
  v2o_gateway.py status   在线退出 0；离线退出 6，并打印怎么启动
  v2o_gateway.py start    已在线就什么也不做；否则用 detached-run 在独立 tmux 会话里拉起，等它上线
                          （要比 Claude 会话活得久，请在 Terminal.app 里运行 `v2o gateway start`）

「在线」= GET /api/status 返回 new-api 的形态（JSON 里 success 为真、data 里有 system_name）。
连不上或超时算离线；有响应但不是这个形态算「端口被别的服务占用」（第六轮 #9），也当离线处理。
鉴权、模型名、5xx、限流由 v2o_llm.py 按原有退出码分流。
  v2o_gateway.py stop     只停 detached-run 里由 `v2o gateway start` 拉起的那个（发 Ctrl-C 让它正常退出），别处起的不碰

配置（环境变量，可写进 ~/.config/v2o/config.sh）:
  V2O_LLM_BASE      默认 http://127.0.0.1:3002/v1；端口从这里取
  V2O_GATEWAY_DIR   new-api 所在目录，默认 ~/Documents/Project/new-api（里面有 ./new-api 可执行文件）
  V2O_GATEWAY_JOB   detached-run 的任务名，默认 new-api
  V2O_DETACHED_RUN  默认 ~/.agents/bin/detached-run
  V2O_VCP           默认 ~/bin/vcp。存在时网关一律交给 vcp 管（2026-12-01）：start = `vcp restart new-api`，
                    stop 遇到 vcp 托管的网关不动它（用 vcp down）。这样 3002 只有一个主人，不会两边各起一个
  V2O_VCP_PIDFILE   默认 ~/Documents/Project/VCPToolBox/.vcp-run/new-api.pid
"""
import json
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
VCP = os.path.expanduser(os.environ.get("V2O_VCP", "~/bin/vcp"))
VCP_PID = os.path.expanduser(os.environ.get("V2O_VCP_PIDFILE", "~/Documents/Project/VCPToolBox/.vcp-run/new-api.pid"))
START_HINT = "在 Terminal.app 里运行 `v2o gateway start` 拉起网关"


def vcp_managed():
    """vcp 的 pid 文件存在且进程还活着 → 这个网关归 vcp 管。"""
    try:
        with open(VCP_PID) as f:
            os.kill(int(f.read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def root(base=BASE):
    u = urllib.parse.urlsplit(base)
    return f"{u.scheme}://{u.netloc}"


def check(base=BASE, timeout=5.0):
    """→ "ok"（是 new-api）/ "foreign"（有响应但不是 new-api）/ "down"（连不上或超时）。"""
    try:
        with urllib.request.urlopen(f"{root(base)}/api/status", timeout=timeout) as r:
            d = json.loads(r.read(200000).decode("utf-8", "replace"))
        return "ok" if d.get("success") and isinstance(d.get("data"), dict) and "system_name" in d["data"] else "foreign"
    except urllib.error.HTTPError:
        return "foreign"
    except (ValueError, AttributeError):
        return "foreign"
    except Exception:
        return "down"


def alive(base=BASE, timeout=5.0):
    return check(base, timeout) == "ok"


def why_down(base=BASE):
    c = check(base)
    return {"ok": "", "foreign": f"{root(base)} 有响应但不是 new-api（端口被别的服务占用？）",
            "down": f"{root(base)} 连不上"}[c]


def status():
    w = why_down()
    pol = os.environ.get("V2O_LLM_DATA_POLICY", "")
    print("数据政策：" + (pol or "未记录（focus 不发给网关；核对上游后在 config.sh 设 V2O_LLM_DATA_POLICY）"))
    if not w:
        print(f"网关：在线（{root()}）")
        return 0
    print(f"网关：离线（{w}）；{START_HINT}")
    return 6


def stop(wait=15):
    if vcp_managed():
        print("网关由 vcp 托管（vcp up / vcp down），v2o 不动它")
        return 0
    if subprocess.run(["tmux", "has-session", "-t", f"=job-{JOB}"], capture_output=True).returncode != 0:
        print(f"没有 detached-run 任务 {JOB} 在运行（别处起的网关不归 v2o 管，不动）")
        return 0
    # 「=名字」精确匹配会话；send-keys 要的是窗格，必须写成「=名字:」，否则报 can't find pane（2026-11-30 实测）
    r = subprocess.run(["tmux", "send-keys", "-t", f"=job-{JOB}:", "C-c"], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"没能给 detached-run 任务 {JOB} 发 Ctrl-C：{(r.stderr or r.stdout).strip()}；看 `{DR} status {JOB}`",
              file=sys.stderr)
        return 1
    for _ in range(wait):
        time.sleep(1)
        if not alive(timeout=1):
            print(f"网关已停止（detached-run 任务 {JOB}）")
            return 0
    print(f"{wait} 秒内没停下；看 `{DR} status {JOB}`", file=sys.stderr)
    return 1


def start(wait=30):
    if alive():
        print(f"网关已在线（{root()}），不用启动")
        return 0
    if os.access(VCP, os.X_OK):
        print("交给 vcp 拉起网关：vcp restart new-api")
        p = subprocess.run([VCP, "restart", "new-api"])
        for _ in range(wait):
            if alive(timeout=2):
                print(f"网关已上线（{root()}，由 vcp 托管）")
                return 0
            time.sleep(1)
        print(f"{wait} 秒内网关没上线（vcp 退出码 {p.returncode}）；看 vcp logs new-api", file=sys.stderr)
        return 6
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
        sys.exit(status())  # exit: 0,6
    if a[0] == "start":
        sys.exit(start())  # exit: 0,1,6,7
    if a[0] == "stop":
        sys.exit(stop())  # exit: 0,1
    print(__doc__)
    sys.exit(2)


if __name__ == "__main__":
    main()
