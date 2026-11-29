#!/usr/bin/env python3
"""v2o 引擎与兜底阶梯的端到端测试（不联网、不花额度）

运行: python3 tests/test_ladder.py        （约 30 秒）
做法: 起一个假的 OpenAI 兼容网关（按剧本返回正常 / 推理失控 / 坏稿 / 500 / 401，流式 SSE），
      PATH 里放假的 claude（只记录参数）和假的 yt-dlp（直接失败），HOME 指向临时目录，
      然后跑真正的 bin/v2o，断言：退出情况、网关收到的请求、Claude 被调用的次数和顺序。
"""
import http.server, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
FX = os.path.join(HERE, "fixture")
URL = "https://www.youtube.com/watch?v=TESTVID0001"


def protocol(note, canvas):
    return (f"===NOTE_MD_BEGIN===\n{note}\n===NOTE_MD_END===\n"
            f"===CANVAS_JSON_BEGIN===\n{canvas}\n===CANVAS_JSON_END===\n")


GOOD = protocol(open(f"{FX}/good_note.md").read(), open(f"{FX}/good_canvas.json").read())
BAD = protocol(open(f"{FX}/good_note.md").read().replace("> [!abstract] 一句话总结\n", ""),  # 缺 abstract → finalize 失败
               open(f"{FX}/good_canvas.json").read())


class Gateway:
    """按剧本逐个返回响应；剧本用完后重复最后一个。记录每个请求体。"""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        gw = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                gw.requests.append(body)
                kind = gw.script[min(len(gw.requests), len(gw.script)) - 1]
                if kind.startswith("http"):
                    self.send_response(int(kind[4:]))
                    if kind == "http429":
                        self.send_header("Retry-After", "1")
                    self.end_headers(); return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream"); self.end_headers()

                def ev(o):
                    self.wfile.write(f"data: {json.dumps(o, ensure_ascii=False)}\n\n".encode()); self.wfile.flush()
                if kind == "stall":  # 发一块后卡住不动：客户端应在读超时后放弃这次起草
                    ev({"choices": [{"delta": {"content": "===NOTE_MD_BEGIN===\n---"}}]})
                    time.sleep(6)
                    return
                if kind == "runaway":  # 只有推理、没有正文，撞上 max_tokens
                    for _ in range(5):
                        ev({"choices": [{"delta": {"reasoning_content": "想想想"}}]})
                    ev({"choices": [{"delta": {}, "finish_reason": "length"}]})
                    ev({"choices": [], "usage": {"completion_tokens": 32000}})
                else:
                    text = GOOD if kind == "ok" else BAD
                    for i in range(0, len(text), 400):
                        ev({"choices": [{"delta": {"content": text[i:i + 400]}}]})
                    ev({"choices": [{"delta": {}, "finish_reason": "stop"}]})
                    ev({"choices": [], "usage": {"completion_tokens": 1000}})
                self.wfile.write(b"data: [DONE]\n\n")

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


class Ladder(unittest.TestCase):
    def run_v2o(self, port, key=True, extra_env=None, broken_ctx=False, no_rg=False):
        home = tempfile.mkdtemp(prefix="v2o-test-")
        self.addCleanup(shutil.rmtree, home, True)
        cache = f"{home}/cache/youtube-TESTVID0001"
        os.makedirs(cache); os.makedirs(f"{home}/vault"); os.makedirs(f"{home}/bin")
        for f in ("ctx.json", "meta.json", "transcript.md"):
            shutil.copy(f"{FX}/{f}", cache)
        if broken_ctx:  # 字幕不是合法 UTF-8：抓取命中缓存时不读它，v2o_llm 读时抛异常 → 内部错误
            with open(f"{cache}/transcript.md", "ab") as f:
                f.write(b"\xff\xfe\xfa bad bytes\n")
        calls = f"{home}/claude_calls.txt"
        argv = f"{home}/claude_argv.txt"
        self.argv_file = argv
        with open(f"{home}/bin/claude", "w") as f:  # 假 claude：记录 --model 和全部参数
            f.write('#!/bin/sh\nprintf "%s\\037" "$@" >> "' + argv + '"\nprintf "\\036" >> "' + argv + '"\n'
                    'm=""\nwhile [ $# -gt 0 ]; do [ "$1" = --model ] && m="$2"; shift; done\n'
                    f'echo "$m" >> "{calls}"\n')
        with open(f"{home}/bin/yt-dlp", "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(f"{home}/bin/claude", 0o755); os.chmod(f"{home}/bin/yt-dlp", 0o755)
        conf = f"{home}/config.sh"
        with open(conf, "w") as f:
            f.write(f'export V2O_VAULT="{home}/vault"\nexport V2O_DEDUPE_DIR="{home}/vault"\n'
                    f'export V2O_INBOX="{home}/videos.md"\n')
        path = f"{home}/bin:/usr/bin:/bin" + ("" if no_rg else ":/opt/homebrew/bin")
        if no_rg:  # 只把 python3 链进来，不给 rg
            os.symlink(sys.executable, f"{home}/bin/python3")
        env = {"PATH": path, "HOME": home, "V2O_CONFIG": conf, "V2O_LLM_READ_TIMEOUT": "2",
               "V2O_LLM_429_SLEEP_SCALE": "0",
               "V2O_CACHE": f"{home}/cache", "V2O_LLM_BASE": f"http://127.0.0.1:{port}/v1",
               "V2O_LLM_TRIM": "0", "LANG": "en_US.UTF-8"}
        if key:
            env["V2O_LLM_KEY"] = "test-key"
        env.update(extra_env or {})
        p = subprocess.run([f"{SKILL}/bin/v2o", URL], env=env, capture_output=True, text=True, timeout=120)
        claude = []
        if os.path.exists(calls):
            with open(calls) as f:
                claude = f.read().split()
        notes = [n for n in os.listdir(f"{home}/vault") if n.endswith(".md")]
        return p, claude, notes

    def scenario(self, script, **kw):
        gw = Gateway(script)
        self.addCleanup(gw.close)
        p, claude, notes = self.run_v2o(gw.port, **kw)
        return gw, p, claude, notes

    def test_ok(self):
        gw, p, claude, notes = self.scenario(["ok"])
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(claude, [])
        self.assertEqual(len(notes), 1)
        self.assertEqual(gw.requests[0].get("reasoning_effort"), "none")  # 默认关推理

    def test_runaway_then_ok_retries_without_reasoning(self):
        gw, p, claude, notes = self.scenario(["runaway", "ok"], extra_env={"V2O_LLM_REASONING": "retry"})
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(claude, [])
        self.assertNotIn("reasoning_effort", gw.requests[0])  # retry 模式：首次带推理
        self.assertEqual(gw.requests[1].get("reasoning_effort"), "none")

    def test_runaway_twice_goes_to_opus_only_after_free_retry(self):
        gw, p, claude, notes = self.scenario(["runaway", "runaway"])
        self.assertEqual(len(gw.requests), 2)
        self.assertEqual(claude, ["opus"])  # 没有稿子：跳过修稿，直接重写（这是最后一级）

    def test_missing_key_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["ok"], key=False, extra_env={"V2O_LLM_KEY_FILE": "/nonexistent"})
        self.assertEqual(claude, [])
        self.assertEqual(gw.requests, [])
        self.assertIn("配置错误", p.stdout + p.stderr)

    def test_auth_failure_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http401"])
        self.assertEqual(claude, [])
        self.assertIn("配置错误", p.stdout + p.stderr)

    def test_gateway_5xx_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http500"])
        self.assertEqual(claude, [])
        self.assertIn("网关不可用", p.stdout + p.stderr)

    def test_gateway_down_pauses_without_claude(self):
        p, claude, notes = self.run_v2o(free_port())
        self.assertEqual(claude, [])
        self.assertIn("网关不可用", p.stdout + p.stderr)

    def test_bad_draft_goes_sonnet_then_opus(self):
        gw, p, claude, notes = self.scenario(["bad"])  # 起草 + 2 轮修错都给坏稿
        self.assertEqual(len(gw.requests), 3)
        self.assertEqual(claude, ["sonnet", "opus"])  # 假 claude 什么都不修，所以两级都会走到

    # —— 第二轮评审 #1：错误分类 ——
    def test_404_model_missing_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http404"])
        self.assertEqual(claude, [])
        self.assertIn("配置错误", p.stdout + p.stderr)

    def test_422_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http422"])
        self.assertEqual(claude, [])

    def test_400_twice_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http400", "http400"])
        self.assertEqual(len(gw.requests), 2)
        self.assertEqual(claude, [])
        self.assertIn("配置错误", p.stdout + p.stderr)

    def test_400_then_ok_succeeds(self):
        gw, p, claude, notes = self.scenario(["http400", "ok"])
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(claude, [])

    def test_429_backoff_then_ok(self):
        gw, p, claude, notes = self.scenario(["http429", "ok"])
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(len(gw.requests), 2)
        self.assertEqual(claude, [])

    def test_429_persistent_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http429"])
        self.assertEqual(len(gw.requests), 3)  # 1 次 + 退避重试 2 次
        self.assertEqual(claude, [])
        self.assertIn("网关不可用", p.stdout + p.stderr)

    def test_stall_times_out_then_retry_ok(self):
        gw, p, claude, notes = self.scenario(["stall", "ok"])
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(claude, [])

    def test_internal_error_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["ok"], broken_ctx=True)
        self.assertEqual(claude, [])
        self.assertIn("内部错误", p.stdout + p.stderr)

    def test_no_rg_still_works(self):
        gw, p, claude, notes = self.scenario(["ok"], no_rg=True)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(claude, [])

    def test_fix_round_succeeds_without_claude(self):
        gw, p, claude, notes = self.scenario(["bad", "ok"])
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(len(gw.requests), 2)
        self.assertEqual(claude, [])

    def test_bad_numeric_config_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["ok"], extra_env={"V2O_LLM_MAX_TOKENS": "abc"})
        self.assertEqual(claude, [])
        self.assertIn("配置错误", p.stdout + p.stderr)

    # —— 第二轮评审 #2：Claude 兜底不给任何目录权限 ——
    def test_claude_gets_no_directory_access(self):
        gw, p, claude, notes = self.scenario(["bad"])
        self.assertEqual(claude, ["sonnet", "opus"])
        calls = [c.split("\x1f") for c in open(self.argv_file).read().split("\x1e") if c.strip()]
        self.assertEqual(len(calls), 2)
        for args in calls:
            self.assertNotIn("--add-dir", args)
            prompt = args[args.index("-p") + 1]
            self.assertIn("/_skill/", prompt)
            self.assertNotIn(os.path.join(SKILL, "references"), prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
