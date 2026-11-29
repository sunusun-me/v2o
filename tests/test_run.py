#!/usr/bin/env python3
"""v2o_run 的单元测试：传给 Claude 的环境变量。运行: python3 tests/test_run.py"""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_run as R  # noqa: E402

BASE = {"PATH": "/bin", "HOME": "/h", "V2O_VAULT": "/v", "V2O_LLM_KEY": "k", "V2O_COOKIES_FILE": "/c",
        "ANTHROPIC_API_KEY": "a", "CLAUDE_CODE_OAUTH_TOKEN": "o", "AWS_SECRET_ACCESS_KEY": "s",
        "AWS_SESSION_TOKEN": "t", "AWS_REGION": "us-east-1", "GOOGLE_APPLICATION_CREDENTIALS": "/g.json",
        "GITHUB_TOKEN": "gh"}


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
