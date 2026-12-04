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


NOTE = open(f"{FX}/good_note.md").read()
CANVAS = open(f"{FX}/good_canvas.json").read()
GOOD = protocol(NOTE, CANVAS)
PAD = "\n".join(f"> - （补充）第 {i} 条重复的补充说明。" for i in range(20))
VERBOSE = protocol(NOTE.replace("> - 机器蜂实验的细节待核实。", "> - 机器蜂实验的细节待核实。\n" + PAD), CANVAS)
DROPKP = protocol(NOTE.replace("- **[[机器蜂]]**：模仿舞蹈也能引导工蜂 [03:00]\n", ""), CANVAS)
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

            def do_GET(self):  # 网关预检：返回 new-api 的 /api/status 形态
                b = json.dumps({"success": True, "message": "", "data": {"system_name": "New API"}}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers()
                self.wfile.write(b)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(raw)
                gw.requests.append(body)
                if b"POISON" in raw:  # 单条被拒（超长 / 审核）：只有这一条的请求 400，最小探针正常
                    self.send_response(400); self.end_headers(); return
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
                if kind == "partial":  # 有开头标记没有结束标记，然后正常结束
                    ev({"choices": [{"delta": {"content": GOOD[:300]}}]})
                    ev({"choices": [{"delta": {}, "finish_reason": "stop"}]})
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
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
                    text = {"ok": GOOD, "bad": BAD, "verbose": VERBOSE, "dropkp": DROPKP}[kind]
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


@unittest.skipIf(os.environ.get("V2O_TEST_NO_PORTS") == "1", "本机不能绑定本地端口（run_all 探测）")
class Ladder(unittest.TestCase):
    def run_v2o(self, port, key=True, extra_env=None, broken_ctx=False, no_rg=False, prep=None, args=None):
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
                    f'env >> "{home}/claude_env.txt"; pwd >> "{home}/claude_cwd.txt"\n'
                    'm=""\nwhile [ $# -gt 0 ]; do [ "$1" = --model ] && m="$2"; shift; done\n'
                    f'echo "$m" >> "{calls}"\n')
        with open(f"{home}/bin/yt-dlp", "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(f"{home}/bin/claude", 0o755); os.chmod(f"{home}/bin/yt-dlp", 0o755)
        self.home = home
        if prep:
            prep(home)
        conf = f"{home}/config.sh"
        with open(conf, "w") as f:
            f.write(f'export V2O_VAULT="{home}/vault"\nexport V2O_DEDUPE_DIR="{home}/vault"\n'
                    f'export V2O_INBOX="{home}/videos.md"\n')
        path = f"{home}/bin:/usr/bin:/bin" + ("" if no_rg else ":/opt/homebrew/bin")
        if no_rg:  # 只把 python3 链进来，不给 rg
            os.symlink(sys.executable, f"{home}/bin/python3")
        env = {"PATH": path, "HOME": home, "V2O_CONFIG": conf, "V2O_LLM_READ_TIMEOUT": "2",
               "V2O_LLM_429_SLEEP_SCALE": "0",
               "V2O_CACHE": f"{home}/cache", "V2O_STATE": f"{home}/state", "V2O_LLM_BASE": f"http://127.0.0.1:{port}/v1",
               "V2O_LLM_TRIM": "0", "LANG": "en_US.UTF-8"}
        if key:
            env["V2O_LLM_KEY"] = "test-key"
        env.update(extra_env or {})
        p = subprocess.run([f"{SKILL}/bin/v2o", *(args or [URL])], env=env, capture_output=True, text=True, timeout=120)
        claude = []
        if os.path.exists(calls):
            with open(calls) as f:
                claude = f.read().split()
        notes = [n for n in os.listdir(f"{home}/vault") if n.endswith(".md")]
        self.vault_notes = {n: open(f"{home}/vault/{n}").read() for n in notes}
        self.llm_log = {}
        lp = f"{home}/cache/youtube-TESTVID0001/llm_log.json"
        if os.path.exists(lp):
            with open(lp) as f:
                self.llm_log = json.load(f)
        return p, claude, notes

    def runs(self):
        p = f"{self.home}/state/runs.jsonl"
        return [json.loads(l) for l in open(p)] if os.path.exists(p) else []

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
        r, = self.runs()  # 第三轮评审 #4：每条链接一行结构化记录
        self.assertEqual((r["code"], r["path"], r["status"]), ("ok", "hy4", "ok"))
        self.assertEqual([s["stage"] for s in r["stages"]], ["dedupe", "fetch", "hy4"])
        self.assertEqual(r["id"], "youtube-TESTVID0001")
        self.assertEqual(r["sub"], {"lang": "zh", "kind": "manual"})
        self.assertIsNotNone(r["draft"]["kp"])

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
        self.assertEqual(self.runs()[0]["code"], "config")

    def test_gateway_5xx_pauses_without_claude(self):
        gw, p, claude, notes = self.scenario(["http500"])
        self.assertEqual(claude, [])
        self.assertIn("网关不可用", p.stdout + p.stderr)

    def test_gateway_down_pauses_without_claude(self):
        p, claude, notes = self.run_v2o(free_port())
        self.assertEqual(claude, [])
        self.assertIn("网关不可用", p.stdout + p.stderr)
        self.assertEqual(self.runs()[0]["code"], "gateway_down")
        self.assertEqual([x["stage"] for x in self.runs()[0]["stages"]], ["dedupe"])  # 抓取前就停，不白下载
        self.assertIn("没有抓取", p.stdout + p.stderr)
        self.assertIn("v2o gateway start", p.stdout + p.stderr)

    def test_gateway_down_inbox_keeps_all_items(self):
        def prep(home):
            with open(f"{home}/videos.md", "w") as f:
                f.write(f"# 收件箱\n\n- {URL}\n- https://www.youtube.com/watch?v=TESTVID0002\n\n## 已处理\n")
        p, claude, notes = self.run_v2o(free_port(), prep=prep, args=["inbox"])
        self.assertEqual(claude, [])
        self.assertEqual(len(self.runs()), 1)  # 第一条就暂停，后面的不再尝试
        inbox = open(f"{self.home}/videos.md").read()
        self.assertIn(URL, inbox.split("## 已处理")[0])
        self.assertIn("TESTVID0002", inbox.split("## 已处理")[0])
        self.assertNotIn("失败", inbox)  # 暂停不记失败次数

    def test_fetch_failure_class_recorded(self):  # 第五轮 #2：抓取失败的归类和关键行写进 runs.jsonl
        def prep(home):
            with open(f"{home}/bin/yt-dlp", "w") as f:
                f.write("#!/bin/sh\n[ \"$1\" = --version ] && { echo 2020.01.01; exit 0; }\n"
                        "echo \"ERROR: [youtube] NEWVID00001: Sign in to confirm you\'re not a bot\" >&2; exit 1\n")
        gw = Gateway(["ok"]); self.addCleanup(gw.close)
        p, claude, notes = self.run_v2o(gw.port, prep=prep, args=["https://www.youtube.com/watch?v=NEWVID00001"])
        r = self.runs()[0]
        self.assertEqual((r["code"], r.get("fail_class")), ("fetch_download", "bot_check"))
        self.assertIn("not a bot", r.get("fail_line", ""))
        self.assertGreater(r.get("ytdlp_age_days") or 0, 1000)
        self.assertEqual(claude, [])

    def test_network_failure_pauses_batch_without_strikes(self):  # 外部评审 #3：环境故障不连累条目出局
        def prep(home):
            with open(f"{home}/bin/yt-dlp", "w") as f:
                f.write("#!/bin/sh\necho \"ERROR: [youtube] NEWVID00003: Read timed out.\" >&2; exit 1\n")
            with open(f"{home}/videos.md", "w") as f:
                f.write("# 收件箱\n\n- https://www.youtube.com/watch?v=NEWVID00003\n"
                        "- https://www.youtube.com/watch?v=NEWVID00004\n\n## 已处理\n")
        gw = Gateway(["ok"]); self.addCleanup(gw.close)
        p, claude, notes = self.run_v2o(gw.port, prep=prep, args=["inbox"], extra_env={"V2O_FETCH_BACKOFF": "0"})
        rs = self.runs()
        self.assertEqual(len(rs), 1)  # 第一条就暂停，第二条没有尝试
        self.assertEqual((rs[0]["status"], rs[0].get("fail_class")), ("paused", "network"))
        inbox = open(f"{self.home}/videos.md").read()
        self.assertNotIn("失败", inbox)
        self.assertIn("NEWVID00003", inbox.split("## 已处理")[0]); self.assertIn("NEWVID00004", inbox.split("## 已处理")[0])
        self.assertIn("环境故障", p.stdout + p.stderr)
        self.assertEqual(claude, [])

    def test_corrupt_cached_meta_is_refetched(self):  # 外部评审 #4：命中缓存也核对，坏的 meta.json 不被复用
        def prep(home):
            open(f"{home}/cache/youtube-TESTVID0001/meta.json", "w").write('{"id": "TESTVID0001", "tit')
        gw = Gateway(["ok"]); self.addCleanup(gw.close)
        p, claude, notes = self.run_v2o(gw.port, prep=prep)
        c = f"{self.home}/cache/youtube-TESTVID0001"
        self.assertFalse(os.path.exists(f"{c}/meta.json")); self.assertFalse(os.path.exists(f"{c}/transcript.md"))  # 坏缓存已清掉
        r = self.runs()[0]
        self.assertEqual(r["status"], "fail"); self.assertTrue(r["code"].startswith("fetch_"))  # 假 yt-dlp 抓不到 → 抓取失败，而不是拿坏缓存继续
        self.assertEqual(claude, [])

    def test_members_only_not_retried_in_inbox(self):  # 实测：历史 9 条 YouTube 下载失败全是会员专属
        def prep(home):
            with open(f"{home}/bin/yt-dlp", "w") as f:
                f.write("#!/bin/sh\necho \"ERROR: [youtube] NEWVID00002: Join this channel to get access to "
                        "members-only content like this video\" >&2; exit 1\n")
            with open(f"{home}/videos.md", "w") as f:
                f.write("# 收件箱\n\n- https://www.youtube.com/watch?v=NEWVID00002\n\n## 已处理\n")
        gw = Gateway(["ok"]); self.addCleanup(gw.close)
        p, claude, notes = self.run_v2o(gw.port, prep=prep, args=["inbox"])
        self.assertEqual(self.runs()[0].get("fail_class"), "age_or_member")
        inbox = open(f"{self.home}/videos.md").read()
        self.assertIn("v2o失败×1: 永久失败：会员专属", inbox)  # 第六轮 #1：第一次只记 1 次
        env = dict(os.environ, PATH=f"{self.home}/bin:/usr/bin:/bin:/opt/homebrew/bin", HOME=self.home,
                   V2O_CONFIG=f"{self.home}/config.sh", V2O_CACHE=f"{self.home}/cache", V2O_STATE=f"{self.home}/state",
                   V2O_LLM_BASE=f"http://127.0.0.1:{gw.port}/v1", V2O_LLM_KEY="k")
        subprocess.run([f"{SKILL}/bin/v2o", "inbox"], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("v2o失败×3", open(f"{self.home}/videos.md").read())  # 连续第二次才记满
        r = subprocess.run([f"{SKILL}/bin/v2o", "retry"], env=env, capture_output=True, text=True, timeout=30)
        self.assertIn("已清掉 1 条", r.stdout)
        self.assertNotIn("v2o失败", open(f"{self.home}/videos.md").read())

    def test_inbox_permanent_needs_two_strikes(self):  # 连续两次才记满；中间夹别的原因不算（取自外部评审补丁）
        d = tempfile.mkdtemp(prefix="v2o-test-"); self.addCleanup(shutil.rmtree, d, True)
        f, url = f"{d}/videos.md", "https://youtu.be/x"
        open(f, "w").write(f"# 收件箱\n\n- {url}\n\n## 已处理\n")

        def fail(why):
            subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_inbox.py", "fail", f, url, why], check=True)
            return open(f).read()
        self.assertIn("v2o失败×1", fail("永久失败：会员专属"))
        self.assertIn("v2o失败×3", fail("永久失败：会员专属"))
        open(f, "w").write(f"# 收件箱\n\n- {url}\n\n## 已处理\n")
        fail("永久失败：会员专属")
        self.assertIn("v2o失败×2", fail("网络错误"))
        self.assertIn("v2o失败×3", fail("永久失败：会员专属"))  # 普通计数到 3，不是两连判

    def test_gateway_down_claude_mode_still_fetches(self):  # V2O_GATEWAY_DOWN=claude：不做预检，照旧回退
        p, claude, notes = self.run_v2o(free_port(), extra_env={"V2O_GATEWAY_DOWN": "claude"})
        self.assertIn("fetch", [x["stage"] for x in self.runs()[0]["stages"]])

    def test_bad_draft_goes_sonnet_then_opus(self):
        gw, p, claude, notes = self.scenario(["bad"])  # 起草 + 2 轮修错都给坏稿
        self.assertEqual(len(gw.requests), 3)
        self.assertEqual(claude, ["sonnet", "opus"])  # 假 claude 什么都不修，所以两级都会走到
        r, = self.runs()
        self.assertEqual(r["code"], "claude_failed")
        self.assertEqual([(s["stage"], s["rc"]) for s in r["stages"]][2:], [("hy4", 2), ("claude_repair", 0), ("claude_rewrite", 0)])
        self.assertEqual(r["fix_rounds"], 2)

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
        self.assertEqual(len(gw.requests), 3)  # 起草 2 次 + 最小探针（剧本末项重复 → 也 400：参数不认，确是全局问题）
        self.assertEqual(gw.requests[2]["max_tokens"], 8)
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

    # —— 第三轮评审 #2/#3 L0：Claude 的工具面与环境（确定性，不调真模型）——
    def test_claude_tool_surface_and_env(self):
        gw, p, claude, notes = self.scenario(["bad"], extra_env={
            "SOME_API_TOKEN": "x", "ANTHROPIC_API_KEY": "keep", "AWS_SECRET_ACCESS_KEY": "aws",
            "AWS_SESSION_TOKEN": "aws", "GOOGLE_APPLICATION_CREDENTIALS": "/g.json"})
        self.assertEqual(claude, ["sonnet", "opus"])
        calls = [c.split("\x1f") for c in open(self.argv_file).read().split("\x1e") if c.strip()]
        fin = f"Bash(python3 {SKILL}/scripts/v2o_finalize.py:*)"
        expect = [(["Read", "Edit", fin], "Read,Edit,Bash"),
                  (["Read", "Write", "Edit", "Glob", "Grep", fin], "Read,Write,Edit,Glob,Grep,Bash")]
        for args, (allowed, tools) in zip(calls, expect):
            self.assertIn("--restricted", args)  # 文件工具限定在工作目录、忽略用户设置
            self.assertEqual(args[args.index("--permission-prompts") + 1], "none")
            self.assertEqual(args[args.index("--tools") + 1], tools)
            self.assertEqual([a for a in args[args.index("--allowedTools") + 1:] if a], allowed)
            self.assertFalse([a for a in args if a.startswith("Bash(rg")])  # rg --pre 能执行任意程序
        env = open(f"{self.home}/claude_env.txt").read()
        self.assertNotIn("V2O_LLM_KEY=", env)
        self.assertNotIn("SOME_API_TOKEN=", env)
        self.assertIn("ANTHROPIC_API_KEY=keep", env)  # Claude 自己的登录不受影响
        for k in ("AWS_SECRET_ACCESS_KEY=", "AWS_SESSION_TOKEN=", "GOOGLE_APPLICATION_CREDENTIALS="):  # 第四轮 #1
            self.assertNotIn(k, env)
        self.assertIn("V2O_VAULT=", env)  # finalize 要用
        cwds = open(f"{self.home}/claude_cwd.txt").read().split()
        self.assertTrue(cwds and all(c.endswith("/cache/youtube-TESTVID0001") for c in cwds), cwds)

    # —— 第三轮评审 #1：一条被网关拒绝的视频不能卡死整个收件箱 ——
    def test_poison_item_does_not_block_inbox(self):
        url2 = "https://www.youtube.com/watch?v=TESTVID0002"

        def two(home):
            with open(f"{home}/cache/youtube-TESTVID0001/transcript.md", "a") as f:
                f.write("\n[05:59] POISON\n")
            c2 = f"{home}/cache/youtube-TESTVID0002"
            os.makedirs(c2)
            for f in ("ctx.json", "meta.json", "transcript.md"):
                with open(f"{FX}/{f}") as src, open(f"{c2}/{f}", "w") as dst:
                    dst.write(src.read().replace("TESTVID0001", "TESTVID0002"))
            with open(f"{home}/videos.md", "w") as f:
                f.write(f"# 待处理视频\n\n- {URL}\n- {url2}\n\n## 已处理\n")
        gw, p, claude, notes = self.scenario(["ok"], prep=two, args=["inbox"])
        self.assertEqual(len(notes), 1, p.stdout + p.stderr)  # 第二条照常处理
        self.assertEqual(claude, ["opus"])  # 被拒的一条走 Claude 重写（假 claude 不产出 → 记失败）
        self.assertEqual(self.llm_log["steps"][-1][:4], "单条被拒")
        self.assertIn({"probe": 0}, self.llm_log["steps"])
        inbox = open(f"{self.home}/videos.md").read()
        self.assertIn("v2o失败×1", inbox.split("## 已处理")[0])
        self.assertIn("TESTVID0002", inbox.split("## 已处理")[1])
        self.assertNotIn("配置错误", p.stdout + p.stderr)
        r1, r2 = self.runs()
        self.assertEqual(r1["code"], "gateway_reject")  # 第四轮 #2：与普通的 Claude 兜底失败分开
        self.assertIn(("hy4", 8), [(s["stage"], s["rc"]) for s in r1["stages"]])
        self.assertEqual((r2["code"], r2["id"]), ("ok", "youtube-TESTVID0002"))

    def test_repeated_reject_skips_claude(self):  # 第四轮 #8：同一条已「被拒 → 重写失败」过，不再烧 Opus
        def seen(home):
            os.makedirs(f"{home}/state", exist_ok=True)
            with open(f"{home}/state/runs.jsonl", "w") as f:
                f.write(json.dumps({"id": "youtube-TESTVID0001", "code": "gateway_reject",
                                    "stages": [{"stage": "hy4", "rc": 8}, {"stage": "claude_rewrite", "rc": 0}]}) + "\n")
        gw, p, claude, notes = self.scenario(["ok"], prep=seen, extra_env={"V2O_LLM_CTX": "1000"})
        self.assertEqual(claude, [])
        self.assertEqual(self.runs()[-1]["code"], "gateway_reject")
        self.assertIn("需要人工处理", p.stdout + p.stderr)

    def test_ctx_precheck_skips_gateway(self):
        gw, p, claude, notes = self.scenario(["ok"], extra_env={"V2O_LLM_CTX": "1000"})
        self.assertEqual(gw.requests, [])
        self.assertEqual(claude, ["opus"])
        self.assertIn("过长", self.llm_log["steps"][-1])

    # —— 第二轮评审 #7：补齐测试 ——
    def test_revise_accepted_end_to_end(self):
        gw, p, claude, notes = self.scenario(["verbose", "ok"], extra_env={"V2O_LLM_TRIM": "1"})
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(len(gw.requests), 2)  # 起草 + 修订
        self.assertEqual(claude, [])
        steps = [s for s in self.llm_log["steps"] if isinstance(s, dict) and "revise" in s]
        self.assertEqual(steps[0]["revise"], "accepted")
        self.assertNotIn("第 19 条重复", list(self.vault_notes.values())[0])

    def test_revise_rejected_keeps_draft(self):
        gw, p, claude, notes = self.scenario(["verbose", "dropkp"], extra_env={"V2O_LLM_TRIM": "1"})
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(claude, [])
        steps = [s for s in self.llm_log["steps"] if isinstance(s, dict) and "revise" in s]
        self.assertEqual(steps[0]["revise"], "rejected")
        self.assertIn("[[机器蜂]]", list(self.vault_notes.values())[0])  # 用的是草稿，被删的知识点还在

    def test_partial_output_retries(self):
        gw, p, claude, notes = self.scenario(["partial", "ok"])
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(len(gw.requests), 2)
        self.assertEqual(claude, [])

    def test_duplicate_via_llm_path(self):
        def seed(home):  # vault 里已有同标题笔记 → finalize 退出 5
            os.makedirs(f"{home}/vault", exist_ok=True)
            with open(f"{home}/vault/2026-11-01 蜜蜂舞蹈：把方向和距离编进动作的语言.md", "w") as f:
                f.write("---\ntitle: \"蜜蜂舞蹈：把方向和距离编进动作的语言\"\n---\n旧笔记\n")
        gw, p, claude, notes = self.scenario(["ok"], prep=seed)
        self.assertEqual(claude, [])
        self.assertIn("重复", p.stdout + p.stderr)
        self.assertEqual(len(notes), 1)  # 没有另存新笔记
        self.assertEqual(self.runs()[0]["code"], "dup")

    def test_stale_lock_is_reclaimed(self):
        def stale(home):  # 上次被 kill -9 留下的锁：记录的进程已不存在
            os.makedirs(f"{home}/cache/.lock", exist_ok=True)
            with open(f"{home}/cache/.lock/pid", "w") as f:
                f.write("999999\n")
        gw, p, claude, notes = self.scenario(["ok"], prep=stale)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
