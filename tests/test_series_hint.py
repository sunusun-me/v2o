#!/usr/bin/env python3
"""合集导入的会员提示：availability 明确受限只提示不拦截；--skip-flagged 才排除（记进排除文件）；字段缺失当作公开"""
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
LISTING = {"_type": "playlist", "title": "测试频道", "entries": [
    {"webpage_url": "https://www.youtube.com/watch?v=PUBLIC00001", "title": "公开视频", "availability": "public"},
    {"webpage_url": "https://www.youtube.com/watch?v=MEMBER00001", "title": "会员视频", "availability": "subscriber_only"},
    {"webpage_url": "https://www.youtube.com/watch?v=NOFIELD0001", "title": "没有字段的视频"},
    {"webpage_url": "https://www.youtube.com/watch?v=PRIVATE0001", "title": "私享视频", "availability": "private"},
]}


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


class SeriesHint(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="v2o-test-")
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(f"{self.d}/bin"); os.makedirs(f"{self.d}/vault")
        with open(f"{self.d}/bin/yt-dlp", "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(LISTING, ensure_ascii=False) + "\nEOF\n")
        os.chmod(f"{self.d}/bin/yt-dlp", 0o755)
        self.inbox = f"{self.d}/videos.md"
        self.env = {**os.environ, "PATH": f"{self.d}/bin:" + os.environ["PATH"], "V2O_SERIES_STATE": f"{self.d}/series.json",
                    "V2O_CREATORS": f"{self.d}/creators.md", "V2O_SKIPPED": f"{self.d}/skipped.md"}

    def series(self, *extra):
        return subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_series.py", self.inbox, f"{self.d}/vault",
                               "https://www.youtube.com/@x/videos", "--all", *extra], env=self.env, capture_output=True, text=True)

    def inbox_cmd(self, *a):
        return subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_inbox.py", *a], env=self.env, capture_output=True, text=True)

    def test_default_imports_everything_and_only_hints(self):
        p = self.series()
        self.assertEqual(p.returncode, 0, p.stderr)
        t = read(self.inbox)
        for v in ("PUBLIC00001", "MEMBER00001", "NOFIELD0001", "PRIVATE0001"):
            self.assertIn(v, t)  # 一个都不丢
        self.assertEqual(t.count("v2o提示:"), 2)  # 只有 subscriber_only 和 private 被标注
        self.assertIn("v2o提示:subscriber_only", t)
        self.assertIn("2 条疑似会员专属", p.stdout)
        self.assertIn("会员视频", p.stdout)  # 提示里要有标题，不是只有数量
        self.assertFalse(os.path.exists(f"{self.d}/skipped.md"))

    def test_hint_does_not_leak_into_focus(self):
        self.series()
        for line in self.inbox_cmd("list", self.inbox).stdout.splitlines():
            self.assertEqual(line.split("\t")[2], "", line)  # 提示不会被当成用户的关注点喂给模型

    def test_skip_flagged_on_import_parks_only_flagged(self):
        p = self.series("--skip-flagged")
        self.assertEqual(p.returncode, 0, p.stderr)
        t = read(self.inbox)
        self.assertIn("PUBLIC00001", t); self.assertIn("NOFIELD0001", t)  # 字段缺失的照常导入
        self.assertNotIn("MEMBER00001", t); self.assertNotIn("PRIVATE0001", t)
        sk = read(f"{self.d}/skipped.md")
        self.assertIn("MEMBER00001", sk); self.assertIn("会员视频", sk); self.assertIn("PRIVATE0001", sk)

    def test_skip_command_after_the_fact(self):
        self.series()
        p = self.inbox_cmd("skip", self.inbox, "--flagged")
        self.assertEqual(p.returncode, 0, p.stderr); self.assertIn("已排除 2 条", p.stdout)
        t = read(self.inbox)
        self.assertNotIn("MEMBER00001", t); self.assertIn("PUBLIC00001", t); self.assertIn("NOFIELD0001", t)
        p = self.inbox_cmd("skip", self.inbox, "https://www.youtube.com/watch?v=NOFIELD0001")  # 按链接手动排除没有提示的
        self.assertIn("已排除 1 条", p.stdout)
        self.assertNotIn("NOFIELD0001", read(self.inbox))
        self.assertEqual(self.inbox_cmd("skip", self.inbox).returncode, 2)

    def test_second_import_does_not_flag_again(self):
        self.series()
        self.assertNotIn("疑似会员专属", self.series().stdout)  # 已在收件箱：不重复提示


if __name__ == "__main__":
    unittest.main()
