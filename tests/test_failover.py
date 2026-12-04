"""模型链自动降级：失效的模型降到链尾并冷却、记录状态，自动换下一个；固定模型时不重排。不联网、不花额度。"""
import os as _os
for _k in [k for k in _os.environ if k.startswith("V2O_")]:  # 测试在出厂默认下跑，不受本机 config.sh 影响
    _os.environ.pop(_k)
import http.server, importlib, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, f"{SKILL}/scripts")
from test_ladder import GOOD, FX  # noqa: E402


def load_llm(**env):
    """按给定环境变量重新加载 v2o_llm（模型链在模块加载时读取）。"""
    keep = {k: os.environ.get(k) for k in env}
    for k in ("V2O_LLM_MODEL", "V2O_LLM_MODELS"):
        os.environ.pop(k, None)
    os.environ.update(env)
    try:
        import v2o_llm
        return importlib.reload(v2o_llm)
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class FakeErr(urllib.error.HTTPError):
    def __init__(self, code, body):
        super().__init__("http://x", code, "err", {}, None)
        self._b = body.encode()

    def read(self, *a):
        return self._b


class Unit(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="v2o-fo-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.state = f"{self.d}/models.json"

    def llm(self, **env):
        return load_llm(V2O_LLM_MODEL_STATE=self.state, **env)

    def test_gone_model_demoted_to_tail_and_logged(self):
        m = self.llm(V2O_LLM_MODELS="a,b@1000,c")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["a", "b", "c"])
        self.assertEqual(m.model_order()[0][1], ("b", 1000))
        m.mark_model("a", "gone", "free period has ended")
        order, cooled = m.model_order()
        self.assertEqual([n for n, _ in order], ["b", "c", "a"])  # 降到链尾，不剔除
        self.assertEqual(cooled[0][:2], ("a", "gone"))
        st = json.load(open(self.state))
        self.assertIn("free period", st["a"]["reason"])
        m.mark_model("a", "ok")  # 恢复后回到原位
        self.assertEqual([n for n, _ in m.model_order()[0]], ["a", "b", "c"])

    def test_cooled_own_model_stays_above_extension(self):  # 2026-12-03：首选冷却只退到自己链之后，不沉到 VCP 兜底之下
        router = f"{self.d}/router.json"
        with open(router, "w") as f:
            json.dump({"presets": {"R": {"defaultModel": "x", "fallbackModels": ["y"]}}}, f)
        m = self.llm(V2O_LLM_MODELS="a,b", V2O_LLM_EXTEND_ROLE="R", V2O_VCP_ROUTER=router)
        self.assertEqual([n for n, _ in m.model_order()[0]], ["a", "b", "x", "y"])
        m.mark_model("a", "busy", "429 quota")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["b", "a", "x", "y"])  # 次选用完，先回头试首选
        m.mark_model("x", "busy", "503")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["b", "a", "y", "x"])  # 扩展模型冷却只在扩展段内后移
        m.mark_model("a", "ok")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["a", "b", "y", "x"])

    def test_protocol_needs_strikes(self):
        m = self.llm(V2O_LLM_MODELS="a,b")
        m.mark_model("a", "protocol", "x")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["a", "b"])  # 一次不算
        m.mark_model("a", "protocol", "x")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["b", "a"])

    def test_cooldown_expires(self):
        m = self.llm(V2O_LLM_MODELS="a,b", V2O_LLM_COOL_BUSY="-5")
        m.mark_model("a", "busy", "503")
        time.sleep(0.01)
        self.assertEqual([n for n, _ in m.model_order()[0]], ["a", "b"])

    def test_pinned_ignores_state(self):
        m = self.llm(V2O_LLM_MODEL="a", V2O_LLM_MODELS="b,c")
        m.mark_model("a", "gone", "x")
        self.assertEqual(m.model_order(), ([("a", None)], []))

    def test_network_errors_are_busy_not_protocol(self):  # R12031121 第 3 条
        m = self.llm(V2O_LLM_MODELS="a")
        W = f"{self.d}/w"; os.makedirs(f"{W}/drafts")

        def boom(*a, **k):
            raise TimeoutError("The read operation timed out")
        m.chat = boom
        with self.assertRaises(m.ModelDown) as c:
            m.draft([{"role": "user", "content": "x"}], {"calls": [], "steps": []}, lambda: None, W, "s", 10, 0)
        self.assertEqual(c.exception.kind, "busy")

    def test_paid_list_broken_fails_closed(self):  # R12031121 第 1b 条
        bad = f"{self.d}/paid.json"; open(bad, "w").write("{not json")
        m = self.llm(V2O_LLM_MODELS="a", V2O_PAID_MODELS=bad)
        self.assertIsNone(m.paid_models())
        self.assertTrue(m.is_paid("deepseek-chat", None))
        self.assertFalse(m.is_paid("x/y:free", None))
        m = self.llm(V2O_LLM_MODELS="a")  # 未配置 = 不设闸门
        self.assertEqual(m.paid_models(), set())

    def test_http_kind(self):
        m = self.llm()
        self.assertEqual(m.http_kind(FakeErr(404, ""))[0], "gone")
        self.assertEqual(m.http_kind(FakeErr(500, "Model x isn't included in OpenCode Go"))[0], "gone")
        self.assertEqual(m.http_kind(FakeErr(400, "This model's free period has ended."))[0], "gone")
        self.assertEqual(m.http_kind(FakeErr(503, "upstream overloaded"))[0], "busy")
        self.assertEqual(m.http_kind(FakeErr(429, ""))[0], "busy")
        self.assertIsNone(m.http_kind(FakeErr(401, ""))[0])

    def test_parse_tolerates_missing_note_end(self):
        m = self.llm()
        note = "---\ntitle: \"x\"\n---\n\n# x\n正文"
        cj = '{"sections": [], "relations": []}'
        full = f"===NOTE_MD_BEGIN===\n{note}\n===NOTE_MD_END===\n===CANVAS_JSON_BEGIN===\n{cj}\n===CANVAS_JSON_END==="
        self.assertEqual(m.parse(full), (note, cj))
        no_end = f"===NOTE_MD_BEGIN===\n{note}\n===CANVAS_JSON_BEGIN===\n{cj}\n===CANVAS_JSON_END==="
        self.assertEqual(m.parse(no_end), (note, cj))  # minimax 实测漏写 NOTE_MD_END
        self.assertEqual(m.parse(f"===NOTE_MD_BEGIN===\n{note}\n"), (None, None))  # 缺 Canvas 仍算不合协议
        glued = f"===NOTE_MD_BEGIN===\n{note}\n===NOTE_MD_END===\n===CANVAS_JSON_BEGIN===\n{cj}===CANVAS_JSON_END===\n"
        self.assertEqual(m.parse(glued), (note, cj))  # nemotron-550b 实测：END 标记紧贴 JSON 同一行

    def test_bad_ctx_spec_is_config_error(self):
        m = self.llm(V2O_LLM_MODELS="a@big")
        with self.assertRaises(SystemExit) as c:
            m.model_order()
        self.assertEqual(c.exception.code, 7)


class Gateway:
    """假网关：dead 模型返回 404「免费期结束」，good 模型正常出稿。"""
    def __init__(self, dead=("dead",), busy=(), picky=()):
        self.calls = []
        gw = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                gw.calls.append(body["model"])
                if body["model"] in picky and body.get("reasoning_effort") == "none":
                    b = json.dumps({"error": {"message": "This model does not support `reasoning_effort` value `none`."}}).encode()
                    self.send_response(400); self.send_header("Content-Length", str(len(b))); self.end_headers()
                    self.wfile.write(b); return
                if body["model"] in dead or body["model"] in busy:
                    code = 404 if body["model"] in dead else 503
                    b = json.dumps({"error": {"message": "This model's free period has ended." if code == 404 else "overloaded"}}).encode()
                    self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers()
                    self.wfile.write(b); return
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
                for i in range(0, len(GOOD), 400):
                    self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': GOOD[i:i + 400]}}]}, ensure_ascii=False)}\n\n".encode())
                self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


class Integration(unittest.TestCase):
    def run_llm(self, gw, **env):
        home = tempfile.mkdtemp(prefix="v2o-fo-")
        self.addCleanup(shutil.rmtree, home, True)
        W = f"{home}/work"; os.makedirs(W); os.makedirs(f"{home}/vault")
        for f in ("ctx.json", "meta.json", "transcript.md"):
            shutil.copy(f"{FX}/{f}", W)
        e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "LANG": "en_US.UTF-8",
             "V2O_LLM_BASE": f"http://127.0.0.1:{gw.port}/v1", "V2O_LLM_KEY": "k", "V2O_LLM_TRIM": "0",
             "V2O_LLM_429_SLEEP_SCALE": "0", "V2O_VAULT": f"{home}/vault", "V2O_DEDUPE_DIR": f"{home}/vault",
             "V2O_LLM_MODEL_STATE": f"{home}/models.json", **env}
        p = subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_llm.py", W], env=e, capture_output=True, text=True, timeout=120)
        st = json.load(open(f"{home}/models.json")) if os.path.exists(f"{home}/models.json") else {}
        log = json.load(open(f"{W}/llm_log.json")) if os.path.exists(f"{W}/llm_log.json") else {}
        return p, st, log, home, e, W

    def test_failover_to_next_model(self):
        gw = Gateway()
        p, st, log, home, e, W = self.run_llm(gw, V2O_LLM_MODELS="dead,good")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        self.assertEqual(gw.calls[:2], ["dead", "good"])
        self.assertEqual(st["dead"]["down_kind"], "gone")
        self.assertTrue(st["good"]["last_ok"])
        self.assertEqual(log["model"], "good")
        self.assertEqual(log["failover"][0]["model"], "dead")
        self.assertEqual(json.load(open(f"{W}/result.json"))["engine"], "good")
        # 第二条：dead 已降到链尾，直接从 good 开始，不再白白调一次 dead
        gw.calls.clear()
        os.makedirs(f"{home}/vault2")
        p2 = subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_llm.py", W], env=dict(e, V2O_VAULT=f"{home}/vault2",
                            V2O_DEDUPE_DIR=f"{home}/vault2"), capture_output=True, text=True, timeout=120)
        self.assertEqual(p2.returncode, 0, p2.stderr[-800:])
        self.assertEqual(gw.calls[0], "good")
        self.assertNotIn("dead", gw.calls)

    def test_adapts_to_model_rejecting_reasoning_none(self):
        gw = Gateway(picky=("picky",))
        p, st, log, *_ = self.run_llm(gw, V2O_LLM_MODELS="picky,good")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        self.assertEqual(log["model"], "picky")  # 没有被误判成下架、也没有换到 good
        self.assertEqual(st["picky"]["reasoning_effort"], "omit")
        self.assertNotIn("down_until", {k: v for k, v in st["picky"].items() if v})
        self.assertNotIn("good", gw.calls)

    def test_all_gone_is_config_error(self):
        p, st, log, *_ = self.run_llm(Gateway(dead=("x", "y")), V2O_LLM_MODELS="x,y")
        self.assertEqual(p.returncode, 7, p.stderr[-500:])
        self.assertEqual({st["x"]["down_kind"], st["y"]["down_kind"]}, {"gone"})

    def test_busy_and_gone_pauses(self):
        p, st, *_ = self.run_llm(Gateway(dead=("x",), busy=("y",)), V2O_LLM_MODELS="x,y")
        self.assertEqual(p.returncode, 6, p.stderr[-500:])
        self.assertEqual(st["y"]["down_kind"], "busy")

    def test_pinned_paid_model_still_gated(self):  # R12031121 第 1a 条：固定模型也要过付费闸门
        home = tempfile.mkdtemp(prefix="v2o-paid-"); self.addCleanup(shutil.rmtree, home, True)
        open(f"{home}/paid.json", "w").write(json.dumps({"models": ["good"]}))
        gw = Gateway()
        p, *_ = self.run_llm(gw, V2O_LLM_MODEL="good", V2O_PAID_MODELS=f"{home}/paid.json",
                             V2O_PAID_CONSENT_FILE=f"{home}/consent")
        self.assertEqual(p.returncode, 6, p.stderr[-500:])
        self.assertEqual(gw.calls, [])

    def test_broken_paid_list_blocks_non_free(self):
        home = tempfile.mkdtemp(prefix="v2o-paid-"); self.addCleanup(shutil.rmtree, home, True)
        open(f"{home}/paid.json", "w").write("{broken")
        gw = Gateway()
        p, *_ = self.run_llm(gw, V2O_LLM_MODELS="good,ok:free", V2O_PAID_MODELS=f"{home}/paid.json",
                             V2O_PAID_CONSENT_FILE=f"{home}/consent")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(gw.calls[0], "ok:free")  # good 未获同意被跳过，:free 照常用
        self.assertNotIn("good", gw.calls)

    def test_no_args_prints_usage(self):  # 第 4 轮评审：原来 IndexError → 70
        p = subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_llm.py"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2, p.stderr[-300:])

    def test_models_cli(self):
        gw = Gateway()
        p, st, log, home, e, W = self.run_llm(gw, V2O_LLM_MODELS="dead,good")
        out = subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_llm.py", "--models"], env=e, capture_output=True, text=True).stdout
        self.assertIn("dead", out); self.assertIn("已降级", out); self.assertIn("good", out)
        r = subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_llm.py", "--models-reset", "dead"], env=e, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("dead", json.load(open(f"{home}/models.json")))


if __name__ == "__main__":
    unittest.main()
