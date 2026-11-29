#!/usr/bin/env python3
"""v2o_runs 的单元测试：记录、原因码兜底、统计、回灌。运行: python3 tests/test_runs.py"""
import json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_runs as R  # noqa: E402

FX = os.path.join(HERE, "fixture")


class Runs(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = f"{self.d}/runs.jsonl"
        self.addCleanup(shutil.rmtree, self.d, True)

    def work(self, name, result=None, log=None):
        W = f"{self.d}/cache/{name}"
        os.makedirs(W)
        for f in ("ctx.json", "transcript.md"):
            shutil.copy(f"{FX}/{f}", W)
        if result is not None:
            json.dump(result, open(f"{W}/result.json", "w"))
        if log is not None:
            json.dump(log, open(f"{W}/llm_log.json", "w"))
        return W

    def test_record_pulls_ctx_and_llm_log(self):
        W = self.work("youtube-A", log={"calls": [{"model": "m1", "usage": {"completion_tokens": 100}}],
                                         "steps": [{"draft_lint": [], "stats": {"knowledge_points": 9, "body_chars": 3000}},
                                                   {"revise": "rejected", "guard": {"ts_keep": 1.0}},
                                                   {"finalize_round": 1, "rc": 0}]})
        self.assertTrue(R.record(self.p, W=W, code="ok", path="hy4"))
        r, = R.load(self.p)
        self.assertEqual((r["id"], r["model"], r["tokens_out"], r["fix_rounds"]), ("youtube-A", "m1", 100, 1))
        self.assertEqual(r["draft"]["kp"], 9)
        self.assertEqual(r["revise"]["result"], "rejected")
        self.assertEqual(r["duration_sec"], 360)

    def test_unknown_code_is_bucketed(self):
        R.record(self.p, code="something_new")
        R.record(self.p)
        self.assertEqual([r["code"] for r in R.load(self.p)], ["unknown", "unknown"])

    def test_record_never_raises(self):
        self.assertFalse(R.record("/nonexistent-dir-xyz/\0bad", code="ok"))

    def live(self, n, dur_min, kp_per_min, chars_per_kp=300, ground=1):
        for _ in range(n):
            kp = round(kp_per_min * dur_min)
            R.record(self.p, code="ok", path="hy4", duration_sec=dur_min * 60, source="live",
                     draft={"kp": kp, "chars": kp * chars_per_kp, "ground": ground, "under": 0},
                     stages=[{"stage": "hy4", "rc": 0, "s": 60}])

    def test_stats_funnel(self):
        self.live(3, 20, 1.2)
        R.record(self.p, code="fetch_no_subs", source="live")
        out = R.stats(R.load(self.p))
        self.assertIn("fetch_no_subs", out)
        self.assertIn("hy4 3", out)

    def test_mix_change_not_drift(self):  # 第四轮 #3：前半多是短视频、后半多是长视频，总数差几倍但密度不变
        for _ in range(10):
            self.live(1, 20, 1.2); self.live(1, 40, 0.8)
        for _ in range(10):
            self.live(1, 50, 0.8); self.live(1, 25, 1.2)
        out = R.stats(R.load(self.p))
        self.assertNotIn("⚠️", out)

    def test_real_drop_flagged(self):  # 同一时长段里知识点密度整体降 40% → 告警（0.72×20 分钟取整为 14 个，即 0.70）
        self.live(10, 20, 1.2); self.live(10, 20, 0.72)
        out = R.stats(R.load(self.p))
        self.assertIn("<30 分钟", out)
        self.assertIn("知识点/分钟: 1.20 → 0.70  ⚠️", out)
        self.assertNotIn("字/知识点: 300.00 → 300.00  ⚠️", out)

    def test_drift_ignores_backfill_and_small_samples(self):  # 实测误报：回灌旧数据 + 7 条样本触发了 3 个告警
        for i in range(6):
            R.record(self.p, code="ok", draft={"kp": 32, "ground": 6, "under": 1}, duration_sec=1800, source="backfill")
        self.live(2, 20, 1.0)
        out = R.stats(R.load(self.p))
        self.assertNotIn("⚠️", out)
        self.assertIn("每桶满 20 条实跑才比较（现在 <30 分钟 2）", out)

    def test_backfill_classifies_and_is_idempotent(self):
        self.work("youtube-OK", result={"name": "n", "engine": "hy4"})
        self.work("youtube-REPAIR", result={"name": "n", "engine": "hy4+claude-sonnet-修稿"})
        self.work("youtube-CLAUDE", result={"name": "n"})
        self.work("youtube-STOPPED")
        cache = f"{self.d}/cache"
        os.makedirs(f"{cache}/youtube-EMPTY")
        os.makedirs(f"{cache}/youtube-META"); open(f"{cache}/youtube-META/meta.json", "w").write("{}")
        os.makedirs(f"{cache}/youtube-ASR"); open(f"{cache}/youtube-ASR/audio.m4a.part", "w").write("")
        self.assertEqual(R.backfill(cache, self.p), 7)
        got = {r["id"]: (r["code"], r["path"]) for r in R.load(self.p)}
        self.assertEqual(got, {"youtube-OK": ("ok", "hy4"), "youtube-REPAIR": ("ok", "hy4+claude_repair"),
                               "youtube-CLAUDE": ("ok", "claude_rewrite"), "youtube-STOPPED": ("unknown", None),
                               "youtube-EMPTY": ("fetch_download", None), "youtube-META": ("fetch_no_subs", None),
                               "youtube-ASR": ("fetch_asr", None)})
        self.assertEqual(R.backfill(cache, self.p), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
