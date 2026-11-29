#!/usr/bin/env python3
"""合集导入对受限视频只提示、不自动跳过（第六轮 #4，见 tests/test_series_hint.py）；收件箱积压提示（第六轮 #10）。不联网。"""
import json, os, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
import v2o_series as S  # noqa: E402


class Series(unittest.TestCase):
    def test_gated_entries_kept_with_availability(self):  # list_series 不过滤：缺失 / 受限都保留，由用户决定
        data = {"_type": "playlist", "title": "T", "entries": [
            {"url": "https://www.youtube.com/watch?v=a", "availability": "public"},
            {"url": "https://www.youtube.com/watch?v=b", "availability": "subscriber_only"},
            {"url": "https://www.youtube.com/watch?v=c", "availability": None},  # 缺失不等于受限，保留
            {"url": "https://www.youtube.com/watch?v=d", "availability": "premium_only"},
            {"url": "https://www.youtube.com/watch?v=e", "availability": "needs_auth"}]}
        real = S.subprocess.run
        S.subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
        try:
            title, urls = S.list_series("https://www.youtube.com/playlist?list=x")
        finally:
            S.subprocess.run = real
        self.assertEqual([e["url"][-1] for e in urls], list("abcde"))  # 一个都不丢
        self.assertEqual([e["url"][-1] for e in urls if e["availability"] in S.GATED], list("bde"))  # 受限的能被识别
        self.assertEqual(urls[2]["availability"], None)  # 缺失不等于受限


class InboxAge(unittest.TestCase):
    def run_age(self, text, age_days):
        p = os.path.join(tempfile.mkdtemp(), "videos.md")
        open(p, "w", encoding="utf-8").write(text)
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "v2o_inbox.py"), "age", p],
                              capture_output=True, text=True, timeout=30).stdout

    def test_backlog_flagged(self):
        out = self.run_age("# 收件箱\n\n- https://www.youtube.com/watch?v=a\n\n## 已处理\n", 5)
        self.assertIn("1 条待办", out); self.assertIn("悄悄积压", out)

    def test_empty_inbox_silent(self):
        self.assertEqual(self.run_age("# 收件箱\n\n## 已处理\n", 9), "")


if __name__ == "__main__":
    unittest.main()
