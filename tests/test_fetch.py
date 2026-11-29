#!/usr/bin/env python3
"""v2o_fetch 的单元测试：字幕完整性闸门、Agent Reach 字段漂移、srt 解析与 transcript 生成。
运行: python3 tests/test_fetch.py"""
import os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_fetch as F  # noqa: E402

SRT = """1
00:00:00,000 --> 00:00:02,000
大家好

2
00:01:05,500 --> 00:01:07,000
第二句

3
01:02:03,000 --> 01:02:05,000
一小时后
"""


class Sanity(unittest.TestCase):
    def lines(self, secs):
        return [(s, f"句子{i}") for i, s in enumerate(secs)]

    def test_normal_passes(self):
        self.assertIsNone(F.sanity(self.lines(range(0, 1320, 60)), 1320))

    def test_truncated_fails(self):  # 实测缓存里 BV1pdh36pEkn：72 分钟视频字幕只到 26%
        msg = F.sanity(self.lines(range(0, 1130, 60)), 4310)
        self.assertIn("截断", msg)

    def test_collapsed_timeline_fails(self):  # 字段改名导致全部 00:00
        msg = F.sanity(self.lines([0, 0, 0, 0, 1300]), 1320)
        self.assertIn("起点", msg)

    def test_reversed_fails(self):
        msg = F.sanity(self.lines([0, 600, 60, 700, 120, 800, 180, 1300]), 1320)
        self.assertIn("倒序", msg)

    def test_unknown_duration_only_checks_order(self):
        self.assertIsNone(F.sanity(self.lines([0, 30, 60]), 0))


class AgentReachDrift(unittest.TestCase):
    def setUp(self):
        self.W = tempfile.mkdtemp()
        self._orig = F.ar_bili

    def tearDown(self):
        F.ar_bili = self._orig

    def test_renamed_fields_rejected(self):  # 评审复现：from/to 改名为 start/end 后全部变成 00:00
        F.ar_bili = lambda b, subtitle=False: {"subtitle": {"items": [
            {"start": 0.0, "end": 2.0, "content": "第一句"}, {"start": 65.0, "end": 66.0, "content": "第二句"}]}}
        self.assertIsNone(F.ar_bili_srt("BV1xxxxxxxxx", self.W))
        self.assertFalse(os.path.exists(f"{self.W}/sub.agent-reach.srt"))

    def test_valid_items_written_with_real_times(self):
        F.ar_bili = lambda b, subtitle=False: {"subtitle": {"items": [
            {"from": 0.0, "to": 2.0, "content": "第一句"}, {"from": 3725.1, "to": 3727, "content": "一小时后"}]}}
        p = F.ar_bili_srt("BV1xxxxxxxxx", self.W)
        self.assertEqual([t for t, _ in F.parse_srt(p)], [0, 3725])


def srt_file(secs):
    p = os.path.join(tempfile.mkdtemp(), "x.srt")
    with open(p, "w") as f:
        for i, t in enumerate(secs):
            f.write(f"{i + 1}\n00:{t // 60:02d}:{t % 60:02d},000 --> 00:{t // 60:02d}:{t % 60:02d},900\n第{i}句\n\n")
    return p


class PickSource(unittest.TestCase):  # 第三轮评审 #5：字幕不合格时降级到下一个来源，而不是直接退出
    def test_truncated_first_source_falls_through(self):
        short, full = srt_file(range(0, 300, 30)), srt_file(range(0, 1320, 30))
        lines, kind, lang, why = F.pick_source([("manual", "zh", lambda: short), ("asr", "auto", lambda: full)], 1320)
        self.assertEqual(kind, "asr")
        self.assertIsNone(why)
        self.assertEqual(lines[-1][0], 1290)

    def test_error_and_missing_sources_skipped(self):
        def boom():
            raise RuntimeError("下载失败")
        full = srt_file(range(0, 600, 30))
        r = F.pick_source([("manual", "zh", lambda: None), ("agent-reach", "zh", boom), ("asr", "auto", lambda: full)], 600)
        self.assertEqual(r[1], "asr")

    def test_all_bad_reports_each(self):
        short = srt_file(range(0, 300, 30))
        lines, kind, lang, why = F.pick_source([("manual", "zh", lambda: short), ("asr", "auto", lambda: short)], 1320)
        self.assertIsNone(lines)
        self.assertIn("manual", why); self.assertIn("asr", why)

    def test_nothing_available(self):
        self.assertIn("没有字幕", F.pick_source([("asr", "auto", lambda: None)], 600)[3])


class Transcript(unittest.TestCase):
    def test_parse_srt_and_build(self):
        p = os.path.join(tempfile.mkdtemp(), "a.srt")
        open(p, "w").write(SRT)
        cues = F.parse_srt(p)
        self.assertEqual([t for t, _ in cues], [0, 65, 3723])
        md = F.build_transcript(F.dedupe(cues), None, 3800)
        self.assertIn("[00:00]", md)
        self.assertIn("[1:02:03]", md)


if __name__ == "__main__":
    unittest.main(verbosity=2)
