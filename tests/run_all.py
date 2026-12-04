#!/usr/bin/env python3
"""统一测试入口（C3 测试密封）：逐个子进程跑 tests/test_*.py，环境与本机隔离。

  python3 tests/run_all.py [-q] [名字子串 ...]

隔离：剥掉所有 V2O_*；每个测试文件一个全新临时 HOME，XDG_CONFIG/CACHE/DATA/STATE_HOME 指向其下；
保留 PATH、TMPDIR；PYTHONDONTWRITEBYTECODE=1。所以 `HOME=/nonexistent python3 tests/run_all.py` 也应全绿。
本机不能绑定 127.0.0.1 端口时，给子进程设 V2O_TEST_NO_PORTS=1，需要端口的用例 skip 而不是 FAIL。
canary_claude.py（会花额度）不在这里跑。任一 FAIL 退出 1。
"""
import os, re, socket, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TIMEOUT = int(os.environ.get("V2O_TEST_TIMEOUT", "300"))


def ports_ok():
    try:
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.close()
        return True
    except OSError:
        return False


def sealed_env(home, no_ports):
    env = {k: v for k, v in os.environ.items() if not k.startswith("V2O_") and not k.startswith("XDG_")}
    env.update(HOME=home, PYTHONDONTWRITEBYTECODE="1",
               XDG_CONFIG_HOME=f"{home}/.config", XDG_CACHE_HOME=f"{home}/.cache",
               XDG_DATA_HOME=f"{home}/.local/share", XDG_STATE_HOME=f"{home}/.local/state")
    for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        os.makedirs(env[k], exist_ok=True)
    if no_ports:
        env["V2O_TEST_NO_PORTS"] = "1"
    return env


def run_one(name, no_ports):
    with tempfile.TemporaryDirectory(prefix="v2o-test-home-") as home:
        t0 = time.time()
        try:
            p = subprocess.run([sys.executable, os.path.join(HERE, name)], cwd=ROOT, env=sealed_env(home, no_ports),
                               capture_output=True, text=True, timeout=TIMEOUT)
            rc, out = p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired as e:
            rc, out = -1, f"超时（{TIMEOUT}s）\n" + ((e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""))
        dt = time.time() - t0
    m = re.findall(r"^Ran (\d+) tests? in", out, re.M)
    ran = int(m[-1]) if m else 0
    sk = re.findall(r"skipped=(\d+)", out)
    skipped = int(sk[-1]) if sk else 0
    if rc != 0:
        status, why = "FAIL", f"退出码 {rc}"
    elif not m:
        status, why = "FAIL", "没有执行任何用例（缺 unittest.main()？）"
    elif ran - skipped <= 0:
        status, why = "SKIP", f"{ran} 个用例全部跳过"
    else:
        status, why = "OK", (f"{ran} 例，跳过 {skipped}" if skipped else f"{ran} 例")
    return status, why, dt, ran, skipped, out


def main(argv):
    quiet = "-q" in argv
    pats = [a for a in argv if a != "-q"]
    tests = sorted(f for f in os.listdir(HERE) if re.fullmatch(r"test_.*\.py", f))
    if pats:
        tests = [t for t in tests if any(p in t for p in pats)]
    if not tests:
        print("没有匹配的测试文件"); return 1
    no_ports = not ports_ok()
    if no_ports:
        print("注意：本机不能绑定 127.0.0.1 端口，需要端口的用例会 SKIP")
    counts, ran_total, skip_total, bad = {"OK": 0, "FAIL": 0, "SKIP": 0}, 0, 0, []
    t_all = time.time()
    for t in tests:
        status, why, dt, ran, skipped, out = run_one(t, no_ports)
        counts[status] += 1; ran_total += ran; skip_total += skipped
        print(f"{status:<4} {dt:5.1f}s  {t}  {why}", flush=True)
        if status == "FAIL":
            bad.append(t)
            if not quiet:
                print("\n".join("      " + x for x in out.rstrip().splitlines()[-25:]))
    print(f"==== {len(tests)} 个文件：OK {counts['OK']}，SKIP {counts['SKIP']}，FAIL {counts['FAIL']}；"
          f"用例 {ran_total}（跳过 {skip_total}）；{time.time() - t_all:.0f}s ====")
    if bad:
        print("失败：" + " ".join(bad) + f"\n单独看详情：python3 tests/{bad[0]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
