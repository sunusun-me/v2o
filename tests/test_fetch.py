#!/usr/bin/env python3
"""v2o_fetch 的单元测试：字幕完整性闸门、Agent Reach 字段漂移、srt 解析与 transcript 生成。
运行: python3 tests/test_fetch.py"""
import os, shutil, subprocess, sys, tempfile, time, unittest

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


class FakeRun:
    def __init__(self, results):
        self.results, self.calls = list(results), 0

    def __call__(self, cmd, **kw):
        self.calls += 1
        rc, err = self.results[min(self.calls, len(self.results)) - 1]
        return subprocess.CompletedProcess(cmd, rc, stdout="out", stderr=err)


class YtdlpRetry(unittest.TestCase):  # 第四轮评审 #7：412/567 限流退避、cookie 问题单独归类
    def setUp(self):
        self._run, self._env = F.subprocess.run, dict(os.environ)
        os.environ.update(V2O_FETCH_BACKOFF="0", V2O_FETCH_RETRIES="3")
        F.COOKIE_BAD.clear()

    def tearDown(self):
        F.subprocess.run = self._run
        os.environ.clear(); os.environ.update(self._env)
        F.COOKIE_BAD.clear()

    def test_rate_limit_retried_then_ok(self):
        F.subprocess.run = fake = FakeRun([(1, "ERROR: HTTP Error 567: Unknown"), (1, "HTTP Error 412"), (0, "")])
        self.assertEqual(F.ytdlp(["x"]).returncode, 0)
        self.assertEqual(fake.calls, 3)

    def test_persistent_rate_limit_gives_up(self):
        F.subprocess.run = fake = FakeRun([(1, "HTTP Error 567")])
        self.assertEqual(F.ytdlp(["x"], check=False).returncode, 1)
        self.assertEqual(fake.calls, 4)  # 1 次 + 3 次重试

    def test_other_error_not_retried(self):
        F.subprocess.run = fake = FakeRun([(1, "ERROR: Unsupported URL")])
        with self.assertRaises(SystemExit) as e:
            F.ytdlp(["x"])
        self.assertEqual((e.exception.code, fake.calls), (4, 1))

    def test_cookie_error_exits_5(self):
        F.subprocess.run = FakeRun([(1, "ERROR: Sign in to confirm you're not a bot. Use --cookies")])
        with self.assertRaises(SystemExit) as e:
            F.ytdlp(["x"])
        self.assertEqual(e.exception.code, 5)

    def cookie_file(self, exp):
        p = os.path.join(tempfile.mkdtemp(), "c.txt")
        open(p, "w").write(f".bilibili.com\tTRUE\t/\tFALSE\t{exp}\tSESSDATA\tabc\n")
        os.environ["V2O_COOKIES_FILE"] = p

    def test_expired_bili_cookie_detected(self):
        self.cookie_file(int(time.time()) - 86400)
        self.assertIn("已于", F.bili_cookie_expired())
        self.cookie_file(int(time.time()) + 86400 * 30)
        self.assertIsNone(F.bili_cookie_expired())

    def test_die_maps_to_5_only_with_cookie_problem(self):
        with self.assertRaises(SystemExit) as e:
            F.die(3)
        self.assertEqual(e.exception.code, 3)
        F.COOKIE_BAD.append("过期")
        with self.assertRaises(SystemExit) as e:
            F.die(3)
        self.assertEqual(e.exception.code, 5)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 ffmpeg")
class ChunkedAsr(unittest.TestCase):  # 第四轮评审 #7：长音频分块转写，每块落盘，失败后只重跑缺的块
    def setUp(self):
        self.W = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.W, True)
        self.audio = f"{self.W}/audio.m4a"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=25",
                        "-c:a", "aac", self.audio], check=True)
        self.calls = []

    def fake(self, fail_at=None):
        def run_chunk(src, outdir, base):
            i = int(base[-3:])
            self.calls.append(i)
            if i == fail_at:
                raise subprocess.CalledProcessError(1, "mlx_whisper")
            self.assertTrue(os.path.exists(src))
            open(base + ".srt", "w").write(f"1\n00:00:01,000 --> 00:00:03,000\n第{i}块\n")
        return run_chunk

    def test_offsets_and_resume(self):
        with self.assertRaises(subprocess.CalledProcessError):  # 第 3 块失败：前两块已落盘
            F.transcribe_chunks(self.audio, self.W, self.fake(fail_at=2), chunk=10)
        self.assertEqual(self.calls, [0, 1, 2])
        self.calls.clear()
        out = F.transcribe_chunks(self.audio, self.W, self.fake(), chunk=10)
        self.assertEqual(self.calls, [2])  # 只重跑缺的那块
        self.assertEqual([(t, x) for t, x in F.parse_srt(out)], [(1, ["第0块"]), (11, ["第1块"]), (21, ["第2块"])])
        self.assertFalse([f for f in os.listdir(f"{self.W}/asr_chunks") if f.endswith(".m4a")])  # 块音频转完即删

    def test_short_audio_single_chunk_uses_original(self):
        out = F.transcribe_chunks(self.audio, self.W, self.fake(), chunk=600)
        self.assertEqual(self.calls, [0])
        self.assertEqual(F.parse_srt(out), [(1, ["第0块"])])
        self.assertTrue(os.path.exists(self.audio))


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
