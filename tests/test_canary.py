#!/usr/bin/env python3
"""v2o canary：取数、冻结基线、对数比值单侧判定、rebase、批次（不联网）"""
import json, math, os, random, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_canary as C  # noqa: E402

VID = "youtube-R4KL-xeNYZE"
VIDS = ["youtube-R4KL-xeNYZE", "youtube-XDCnpgTcQMo", "bilibili-BV1Toxx6nEAd"]


def row(vid=VID, kp=30, chars=8000, rc=0, model="tencent/hy4-flash:free", prompt="p1", lint="l1", batch="b0"):
    return {"ts": "2026-11-29T00:00:00", "id": vid, "rc": rc, "kp": kp, "chars": chars, "ground": 0,
            "coverage": "2/2", "secs": 60, "model": model, "prompt_sha": prompt, "lint_sha": lint, "batch": batch}


def base(n=10, sigma=0.14, rng=None):
    rng = rng or random.Random(0)
    return [row(v, kp=max(1, round(25 * math.exp(rng.gauss(0, sigma)))),
                chars=round(8000 * math.exp(rng.gauss(0, sigma * 0.7))), batch=f"s{i}")
            for i in range(n) for v in VIDS]


def batch(scale=1.0, runs=2, sigma=0.14, rng=None, name="new", **kw):
    rng = rng or random.Random(1)
    return [row(v, kp=max(1, round(25 * scale * math.exp(rng.gauss(0, sigma)))),
                chars=round(8000 * scale * math.exp(rng.gauss(0, sigma * 0.7))), batch=name, **kw)
            for _ in range(runs) for v in VIDS]


class Canary(unittest.TestCase):
    def setUp(self):
        self.ids = C.IDS
        C.IDS = VIDS

    def tearDown(self):
        C.IDS = self.ids

    def test_pinned_model(self):  # 2026-12-03：canary 固定链头，不随链降级换模型
        self.assertEqual(C.pinned_model({"V2O_LLM_MODELS": " a:free , b "}), "a:free")
        self.assertEqual(C.pinned_model({"V2O_LLM_MODELS": "a,b", "V2O_LLM_MODEL": "c"}), "c")
        self.assertEqual(C.pinned_model({"V2O_LLM_MODELS": "a,b", "V2O_LLM_MODEL": "c", "V2O_CANARY_MODEL": "d"}), "d")
        self.assertEqual(C.pinned_model({"V2O_CANARY_MODEL": "  ", "V2O_LLM_MODELS": "a"}), "a")
        self.assertIsNone(C.pinned_model({}))

    def test_rows_from_bench(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(f"{d}/{VID}")
        json.dump({"lint": {"sha1": "abc"}, "rows": [{"id": VID, "rc": 0, "points": 22, "body_chars": 6200,
                                                     "ground": 1, "coverage": "2/2", "secs": 63}]}, open(f"{d}/bench.json", "w"))
        json.dump({"calls": [{"model": "m-a"}, {"model": "m-b"}]}, open(f"{d}/{VID}/llm_log.json", "w"))
        r, = C.rows_from_bench(d, "live", "B1")
        self.assertEqual((r["kp"], r["chars"], r["model"], r["lint_sha"], r["batch"]), (22, 6200, "m-b", "abc", "B1"))

    def test_needs_baseline_before_judging(self):  # 第六轮 #2：基线满 8 次才判定
        out = C.report(base(7))
        self.assertIn("基线还在建", out)
        self.assertIn("无告警", out)

    def test_normal_batch_ok(self):
        self.assertIn("无告警", C.report(base() + batch(1.0)))

    def test_systematic_drop_flagged(self):
        out = C.report(base() + batch(0.75))
        self.assertIn("⚠️", out)
        self.assertIn("知识点降到基线的", out)

    def test_increase_not_flagged(self):  # 只看下降
        self.assertNotIn("降到", C.report(base() + batch(1.4)))

    def test_baseline_frozen_against_contamination(self):  # 8 批退化记录进了历史，基线不跟着下移
        h = base()
        for i in range(8):
            h += batch(0.75, runs=1, rng=random.Random(10 + i), name=f"bad{i}")
        self.assertIn("知识点降到基线的", C.report(h + batch(0.75)))

    def test_rebase_restarts_baseline(self):  # 有意改动后 rebase：新基线按改动后的水平建，不再告警
        h = base() + batch(0.75) + [{"rebase": "2026-11-29T10:00:00", "why": "换提示词"}]
        self.assertIn("基线还在建", C.report(h + batch(0.75, name="after")))
        newbase = [dict(r, kp=round(r["kp"] * 0.75), chars=round(r["chars"] * 0.75), batch="n" + r["batch"])
                   for r in base(rng=random.Random(5))]
        self.assertIn("无告警", C.report(h + newbase + batch(0.75, name="after2")))

    def test_only_latest_batch_judged(self):  # 旧的一批很差、最新一批正常 → 不告警
        self.assertIn("无告警", C.report(base() + batch(0.5, name="old") + batch(1.0, name="latest")))

    def test_model_change_and_own_change_noted(self):
        out = C.report(base() + batch(1.0, model="tencent/hy5:free", prompt="p2"))
        self.assertIn("模型名变了", out)
        self.assertIn("提示词在基线之后改过", out)

    def test_failure_flagged(self):
        b = batch(1.0); b[-1] = dict(b[-1], rc=2)
        self.assertIn("退出码 2", C.report(base() + b))

    def test_blind_period_uses_old_baseline_loosely(self):  # 第六轮 #3
        h = base() + [{"rebase": "2026-11-29T10:00:00", "why": "x"}]
        self.assertIn("大幅退化", C.report(h + batch(0.5, name="b1")))
        out = C.report(h + batch(0.8, name="b1"))
        self.assertIn("盲区宽松判定", out); self.assertNotIn("⚠️", out)

    def test_new_baseline_compared_with_old(self):  # 第六轮 #3：防止 rebase 一键接受退化模型
        h = base() + [{"rebase": "2026-11-29T10:00:00", "why": "x"}]
        worse = [dict(r, kp=round(r["kp"] * 0.6), chars=round(r["chars"] * 0.6), batch="n" + r["batch"])
                 for r in base(rng=random.Random(5))]
        self.assertIn("新基线知识点只有旧基线的", C.report(h + worse + batch(0.6, name="after")))
        same = [dict(r, batch="n" + r["batch"]) for r in base(rng=random.Random(5))]
        out = C.report(h + same + batch(1.0, name="after"))
        self.assertIn("新基线 / 旧基线", out); self.assertNotIn("⚠️", out)

    def test_double_rebase_finds_last_full_baseline(self):
        h = base() + [{"rebase": "a"}] + [{"rebase": "b"}]
        self.assertIn("大幅退化", C.report(h + batch(0.5, name="b1")))

    def test_large_sigma_warns_low_power(self):
        out = C.report(base(sigma=0.4, rng=random.Random(3)) + batch(1.0, sigma=0.4))
        self.assertIn("功效不足", out)

    def test_false_alarm_and_power_by_simulation(self):  # σ=0.14（11-29 实测），3 条 × 2 次
        fa = sum("⚠️" in C.report(base(rng=random.Random(i)) + batch(1.0, rng=random.Random(1000 + i)))
                 for i in range(300)) / 300
        hit = sum("降到" in C.report(base(rng=random.Random(i)) + batch(0.75, rng=random.Random(2000 + i)))
                  for i in range(300)) / 300
        self.assertLess(fa, 0.10, fa)
        self.assertGreater(hit, 0.90, hit)


if __name__ == "__main__":
    unittest.main(verbosity=2)
