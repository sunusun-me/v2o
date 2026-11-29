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

    def test_stats_funnel_and_drift(self):
        for i in range(20):  # 后一半知识点骤降 → 漂移告警；事实问题 1→1.5 属于小数波动，不告警
            R.record(self.p, code="ok", path="hy4", draft={"kp": 30 if i < 10 else 12, "chars": 7000,
                     "ground": 1 if i < 10 else 1.5, "under": 0}, stages=[{"stage": "hy4", "rc": 0, "s": 60}], source="live")
        R.record(self.p, code="fetch_no_subs", source="live")
        out = R.stats(R.load(self.p))
        self.assertIn("fetch_no_subs", out)
        self.assertIn("hy4 20", out)
        self.assertIn("知识点: 30 → 12  ⚠️", out)
        self.assertNotIn("事实问题: 1 → 1.5  ⚠️", out)
        self.assertNotIn("字数: 7000 → 7000  ⚠️", out)

    def test_drift_ignores_backfill_and_small_samples(self):  # 实测误报：回灌旧数据 + 7 条样本触发了 3 个告警
        for i in range(6):
            R.record(self.p, code="ok", draft={"kp": 32, "ground": 6, "under": 1}, source="backfill")
        for i in range(2):
            R.record(self.p, code="ok", draft={"kp": 21, "ground": 3, "under": 0}, source="live")
        out = R.stats(R.load(self.p))
        self.assertNotIn("⚠️", out)
        self.assertIn("实跑成功 2 条，满 20 条后开始比较", out)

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
