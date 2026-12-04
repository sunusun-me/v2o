#!/usr/bin/env python3
"""v2o_run 的单元测试：传给 Claude 的环境变量。运行: python3 tests/test_run.py"""
import json, os, subprocess, sys, tempfile, shutil, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_run as R  # noqa: E402

BASE = {"PATH": "/bin", "HOME": "/h", "V2O_VAULT": "/v", "V2O_LLM_KEY": "k", "V2O_COOKIES_FILE": "/c",
        "ANTHROPIC_API_KEY": "a", "CLAUDE_CODE_OAUTH_TOKEN": "o", "AWS_SECRET_ACCESS_KEY": "s",
        "AWS_SESSION_TOKEN": "t", "AWS_REGION": "us-east-1", "GOOGLE_APPLICATION_CREDENTIALS": "/g.json",
        "GITHUB_TOKEN": "gh", "ANTHROPIC_OTHER_SECRET": "x", "ANTHROPIC_BASE_URL": "http://gw"}


class ClaudeEnv(unittest.TestCase):
    def env(self, **extra):
        orig = R.E
        R.E = dict(BASE, **extra)
        try:
            return R.claude_env()
        finally:
            R.E = orig

    def test_default_drops_cloud_and_other_secrets(self):  # 第四轮评审 #1
        e = self.env()
        for k in ("V2O_LLM_KEY", "V2O_COOKIES_FILE", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                  "GOOGLE_APPLICATION_CREDENTIALS", "GITHUB_TOKEN"):
            self.assertNotIn(k, e)
        for k in ("PATH", "HOME", "V2O_VAULT", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "AWS_REGION"):
            self.assertIn(k, e)

    def test_bedrock_keeps_aws_only(self):
        e = self.env(CLAUDE_CODE_USE_BEDROCK="1")
        self.assertIn("AWS_SECRET_ACCESS_KEY", e)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", e)

    def test_vertex_keeps_google_only(self):
        e = self.env(CLAUDE_CODE_USE_VERTEX="1")
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", e)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", e)


    def test_exact_whitelist(self):  # R12031105 第 4 条：不再按 ANTHROPIC_ 前缀放行
        e = self.env()
        self.assertNotIn("ANTHROPIC_OTHER_SECRET", e)
        self.assertIn("ANTHROPIC_BASE_URL", e)  # 名字不像密钥的照常保留


class Budget(unittest.TestCase):  # R12031121 第 1c 条
    def args(self, **env):
        orig = R.E
        R.E = dict(env)
        try:
            return R.claude_args("/w", "p", "opus", ["Read"], "v2o_finalize.py")
        finally:
            R.E = orig

    def test_default_budget(self):
        a = self.args()
        self.assertEqual(a[a.index("--max-budget-usd") + 1], "2")

    def test_budget_override_and_off(self):
        a = self.args(V2O_CLAUDE_BUDGET="0.5")
        self.assertEqual(a[a.index("--max-budget-usd") + 1], "0.5")
        self.assertNotIn("--max-budget-usd", self.args(V2O_CLAUDE_BUDGET="off"))

    def test_envint_tolerates_typo(self):
        orig = R.E
        R.E = {"V2O_REJECT_REWRITES": "abc"}
        try:
            self.assertEqual(R.envint("V2O_REJECT_REWRITES", 1), 1)
        finally:
            R.E = orig


FAKE_FETCH = """import os, sys, time
mode = os.environ.get("FAKE_FETCH", "ok")
if mode == "sleep":
    time.sleep(30)
if mode == "empty":
    sys.exit(0)
W = os.path.join(os.environ["FAKE_HOME"], "work")
os.makedirs(W, exist_ok=True)
open(os.path.join(W, "transcript.md"), "w").write("[00:01] x\\n")
open(os.path.join(W, "ctx.json"), "w").write("{}")
print(W)
"""


class Ladder(unittest.TestCase):
    """整条 v2o_run：超时、命令不存在、空输出、成本熔断（R12031121 第 1c、2 条；第 4 轮评审）。"""
    def setUp(self):
        self.h = tempfile.mkdtemp(prefix="v2o-run-"); self.addCleanup(shutil.rmtree, self.h, True)
        self.skill = f"{self.h}/skill"; os.makedirs(f"{self.skill}/scripts"); os.makedirs(f"{self.skill}/references")
        open(f"{self.skill}/scripts/v2o_dedupe.py", "w").write("")
        open(f"{self.skill}/scripts/v2o_fetch.py", "w").write(FAKE_FETCH)
        open(f"{self.skill}/SKILL.md", "w").write("x")
        os.makedirs(f"{self.h}/bin")
        open(f"{self.h}/bin/claude", "w").write("#!/bin/sh\necho claude >> \"$FAKE_HOME/claude_calls\"\n")
        os.chmod(f"{self.h}/bin/claude", 0o755)
        self.cache = f"{self.h}/cache"

    def run_v2o(self, **env):
        e = {"PATH": f"{self.h}/bin:" + os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.h, "LANG": "C.UTF-8",
             "SKILL": self.skill, "V2O_CACHE": self.cache, "V2O_STATE": f"{self.h}/state", "V2O_LOG": f"{self.h}/v2o.log", "V2O_VAULT": f"{self.h}/vault",
             "FAKE_HOME": self.h, "V2O_GATEWAY_DOWN": "claude", **env}
        os.makedirs(self.cache, exist_ok=True)
        open(f"{self.cache}/.why", "w").write("上一次的旧原因\n")
        p = subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "scripts", "v2o_run.py"),
                            "https://www.youtube.com/watch?v=abc"], env=e, capture_output=True, text=True, timeout=60)
        why = open(f"{self.cache}/.why").read() if os.path.exists(f"{self.cache}/.why") else ""
        rf = f"{self.h}/state/runs.jsonl"
        runs = [json.loads(x) for x in open(rf)] if os.path.exists(rf) else []
        return p, why, runs

    def test_fetch_timeout(self):
        p, why, runs = self.run_v2o(FAKE_FETCH="sleep", V2O_FETCH_TIMEOUT="1", V2O_ENGINE="claude")
        self.assertEqual(p.returncode, 1, p.stderr[-500:])
        self.assertIn("超过 1 秒", why)
        self.assertEqual(len(runs), 1)

    def test_empty_fetch_output_no_root_paths(self):
        p, why, runs = self.run_v2o(FAKE_FETCH="empty", V2O_ENGINE="claude")
        self.assertEqual(p.returncode, 1, p.stderr[-500:])
        self.assertIn("没有输出工作目录", why)
        self.assertFalse(os.path.exists(f"{self.h}/claude_calls"))

    def test_llm_command_missing_pauses(self):
        p, why, runs = self.run_v2o(V2O_ENGINE="hy4", V2O_VENV_PY=f"{self.h}/no-such-python")
        self.assertEqual(p.returncode, 7, p.stderr[-500:])
        self.assertIn("无法运行", why)
        self.assertNotIn("旧原因", why)
        self.assertEqual(runs[-1]["code"], "internal")
        self.assertFalse(os.path.exists(f"{self.h}/claude_calls"))  # 不回退 Claude 烧额度

    def test_claude_streak_breaker(self):
        os.makedirs(self.cache, exist_ok=True)
        json.dump({"batch": "b1", "n": 3}, open(f"{self.cache}/.claude_streak.json", "w"))
        p, why, runs = self.run_v2o(V2O_ENGINE="claude", V2O_BATCH="b1")
        self.assertEqual(p.returncode, 7, p.stderr[-500:])
        self.assertIn("连续 3 条", why)
        self.assertFalse(os.path.exists(f"{self.h}/claude_calls"))
        p, why, runs = self.run_v2o(V2O_ENGINE="claude", V2O_BATCH="b2")  # 新的一批重新计数
        self.assertTrue(os.path.exists(f"{self.h}/claude_calls"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
