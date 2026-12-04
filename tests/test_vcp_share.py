#!/usr/bin/env python3
"""与 vcp 共用（2026-12-01）：vcp bench 判定不可用的模型降到链尾；角色预设可接到链尾；网关归 vcp 托管时 v2o 不停它"""
import os as _os
for _k in [k for k in _os.environ if k.startswith("V2O_")]:  # 测试在出厂默认下跑，不受本机 config.sh 影响
    _os.environ.pop(_k)
import json, os, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, HERE)
from test_failover import load_llm  # noqa: E402


class BenchShare(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.bench = os.path.join(self.d, "latest.json")
        self.router = os.path.join(self.d, "router.json")
        self.state = os.path.join(self.d, "models.json")
        with open(self.bench, "w") as f:
            json.dump({"results": [{"model": "a", "available": False, "error": "HTTP 404"},
                                   {"model": "b", "available": True}]}, f)
        with open(self.router, "w") as f:
            json.dump({"presets": {"VCPRoleGeneral": {"defaultModel": "b", "fallbackModels": ["x", "y"]}}}, f)

    def llm(self, **extra):
        return load_llm(V2O_LLM_MODELS="a,b,c", V2O_LLM_MODEL_STATE=self.state, V2O_BENCH_RESULTS=self.bench,
                        V2O_VCP_ROUTER=self.router, **extra)

    def test_bench_unavailable_goes_to_tail(self):
        order, cooled = self.llm().model_order()
        self.assertEqual([n for n, _ in order], ["b", "c", "a"])
        self.assertEqual(cooled[0][:2], ("a", "bench"))

    def test_stale_bench_ignored(self):
        old = time.time() - 10 * 86400
        os.utime(self.bench, (old, old))
        self.assertEqual([n for n, _ in self.llm().model_order()[0]], ["a", "b", "c"])

    def test_missing_bench_ignored(self):
        os.remove(self.bench)
        self.assertEqual([n for n, _ in self.llm().model_order()[0]], ["a", "b", "c"])

    def test_extend_role_appends_new_models_only(self):
        m = self.llm(V2O_LLM_EXTEND_ROLE="VCPRoleGeneral")
        self.assertEqual([n for n, _ in m.model_order()[0]], ["b", "c", "a", "x", "y"])  # 2026-12-03：自己链里降级的仍排在 VCP 扩展之前

    def test_pinned_model_untouched(self):
        m = load_llm(V2O_LLM_MODEL="a", V2O_BENCH_RESULTS=self.bench, V2O_VCP_ROUTER=self.router,
                     V2O_LLM_EXTEND_ROLE="VCPRoleGeneral", V2O_LLM_MODEL_STATE=self.state)
        self.assertEqual(m.model_order(), ([("a", None)], []))


class GatewayVcp(unittest.TestCase):
    def test_stop_leaves_vcp_managed_gateway(self):
        d = tempfile.mkdtemp(); pid = os.path.join(d, "new-api.pid")
        with open(pid, "w") as f:
            f.write(str(os.getpid()))   # 一个肯定活着的进程
        env = dict(os.environ, V2O_VCP_PIDFILE=pid)
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "v2o_gateway.py"), "stop"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0); self.assertIn("vcp 托管", p.stdout); self.assertIn("不动", p.stdout)

    def test_dead_pidfile_is_not_vcp_managed(self):
        d = tempfile.mkdtemp(); pid = os.path.join(d, "new-api.pid")
        with open(pid, "w") as f:
            f.write("999999")
        env = dict(os.environ, V2O_VCP_PIDFILE=pid, V2O_GATEWAY_JOB="v2o-test-nojob-xyz")
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "v2o_gateway.py"), "stop"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0); self.assertNotIn("vcp 托管", p.stdout)


if __name__ == "__main__":
    unittest.main()


class PaidGate(unittest.TestCase):
    """付费模型（paid-models.json）只做兜底：未获同意不调用；V2O_ALLOW_PAID=1 或 30 分钟内同意过则放行"""
    def run_gated(self, **env):
        from test_failover import Gateway, Integration
        d = tempfile.mkdtemp(); paid = os.path.join(d, "paid.json")
        with open(paid, "w") as f:
            json.dump({"models": ["paidm"]}, f)
        gw = Gateway(dead=("dead",))
        t = Integration("test_models_cli"); t.addCleanup = lambda *a, **k: None
        p, st, log, *_ = t.run_llm(gw, V2O_LLM_MODELS="dead,paidm", V2O_PAID_MODELS=paid,
                                   V2O_PAID_CONSENT_FILE=os.path.join(d, "consent"), **env)
        return p, gw, log, d

    def test_unattended_never_calls_paid(self):
        p, gw, log, _ = self.run_gated()
        self.assertEqual(p.returncode, 6, p.stderr[-500:])
        self.assertEqual(gw.calls, ["dead"])
        self.assertEqual(log["failover"][-1]["kind"], "paid")
        self.assertIn("付费", p.stderr)

    def test_allow_env_calls_paid(self):
        p, gw, log, _ = self.run_gated(V2O_ALLOW_PAID="1")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertEqual(gw.calls[:2], ["dead", "paidm"])

    def test_recent_consent_file_calls_paid(self):
        d = tempfile.mkdtemp(); c = os.path.join(d, "consent")
        open(c, "w").write("x")
        from test_failover import Gateway, Integration
        paid = os.path.join(d, "paid.json"); json.dump({"models": ["paidm"]}, open(paid, "w"))
        gw = Gateway(dead=("dead",)); t = Integration("test_models_cli"); t.addCleanup = lambda *a, **k: None
        p, *_ = t.run_llm(gw, V2O_LLM_MODELS="dead,paidm", V2O_PAID_MODELS=paid, V2O_PAID_CONSENT_FILE=c)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertIn("paidm", gw.calls)
