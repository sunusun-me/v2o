#!/usr/bin/env python3
"""v2o_canary 的单元测试：从 bench 输出取数、历史判定。运行: python3 tests/test_canary.py"""
import json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_canary as C  # noqa: E402

VID = "youtube-R4KL-xeNYZE"


VIDS = ["youtube-R4KL-xeNYZE", "youtube-XDCnpgTcQMo", "bilibili-BV1Toxx6nEAd"]


def row(vid=VID, kp=30, chars=8000, rc=0, model="tencent/hy4-flash:free", prompt="p1", lint="l1"):
    return {"ts": "2026-11-29T00:00:00", "id": vid, "rc": rc, "kp": kp, "chars": chars, "ground": 0,
            "coverage": "2/2", "secs": 60, "model": model, "prompt_sha": prompt, "lint_sha": lint}


def hist(last_scale=1.0, **last_kw):
    """3 条视频各 6 次历史（知识点 20–30 波动）+ 最新一次按比例缩放。"""
    h = [row(v, kp=k, chars=k * 300) for v in VIDS for k in (20, 24, 26, 28, 30, 22)]
    return h + [row(v, kp=round(25 * last_scale), chars=round(25 * last_scale) * 300, **last_kw) for v in VIDS]


class Canary(unittest.TestCase):
    def setUp(self):
        self.ids = C.IDS
        C.IDS = VIDS

    def tearDown(self):
        C.IDS = self.ids

    def test_rows_from_bench(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(f"{d}/{VID}")
        json.dump({"lint": {"sha1": "abc"}, "rows": [{"id": VID, "rc": 0, "points": 22, "body_chars": 6200,
                                                     "ground": 1, "coverage": "2/2", "secs": 63}]}, open(f"{d}/bench.json", "w"))
        json.dump({"calls": [{"model": "m-a"}, {"model": "m-b"}]}, open(f"{d}/{VID}/llm_log.json", "w"))
        r, = C.rows_from_bench(d, "live")
        self.assertEqual((r["kp"], r["chars"], r["model"], r["lint_sha"]), (22, 6200, "m-b", "abc"))

    def test_needs_history_before_judging(self):
        out = C.report([row(kp=30), row(kp=5)])
        self.assertIn("满 5 次后计入判定", out)
        self.assertIn("无告警", out)

    def test_normal_variation_ok(self):  # 单条偏低（一条 15、一条 32）但平均正常，不告警
        h = [row(v, kp=k, chars=k * 300) for v in VIDS for k in (20, 24, 26, 28, 30, 22)]
        h += [row(VIDS[0], kp=15, chars=4500), row(VIDS[1], kp=32, chars=9600), row(VIDS[2], kp=27, chars=8100)]
        self.assertIn("无告警", C.report(h))

    def test_systematic_drop_flagged(self):  # 三条一起降到 60%
        out = C.report(hist(0.6))
        self.assertIn("⚠️", out)
        self.assertIn("知识点整体偏到 60%", out)

    def test_model_change_flagged_and_own_change_noted(self):
        out = C.report(hist(1.0, model="tencent/hy5:free", prompt="p2"))
        self.assertIn("模型名变了", out)
        self.assertIn("提示词比上次改过", out)

    def test_failure_flagged(self):
        h = hist(1.0)
        h[-1] = dict(h[-1], rc=2)
        self.assertIn("退出码 2", C.report(h))


if __name__ == "__main__":
    unittest.main(verbosity=2)
