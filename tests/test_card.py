#!/usr/bin/env python3
"""发给网关的任务卡：同频道笔记名按行切（文件名带空格）；ctx 里的本机路径不外发（第五轮 #9）"""
import os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_llm as L  # noqa: E402


class Card(unittest.TestCase):
    def setUp(self):
        self.v = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.v, True)
        for name in ("2026-10-05 斯坦福 CS329A 第 4 讲：Agent 如何变强", "无空格笔记"):
            open(f"{self.v}/{name}.md", "w", encoding="utf-8").write('---\nchannel: "AI懶人報"\n---\n')
        open(f"{self.v}/别的频道.md", "w", encoding="utf-8").write('---\nchannel: "x"\n---\n')
        self._vault, L.VAULT = L.VAULT, self.v

    def tearDown(self):
        L.VAULT = self._vault

    @unittest.skipUnless(shutil.which("rg"), "需要 rg")
    def test_names_with_spaces_kept_whole(self):
        ctx = {"channel": "AI懶人報"}
        self.assertEqual(sorted(L.vault_names(ctx)), ["2026-10-05 斯坦福 CS329A 第 4 讲：Agent 如何变强", "无空格笔记"])
        self.assertIn("- 2026-10-05 斯坦福 CS329A 第 4 讲：Agent 如何变强", L.vault_hits(ctx))

    def test_focus_only_sent_with_policy(self):  # 第六轮 #5
        ctx = {"title": "t", "focus": "我私人的关注点"}
        old = os.environ.pop("V2O_LLM_DATA_POLICY", None)
        try:
            self.assertNotIn("focus", L.card_ctx(ctx))
            os.environ["V2O_LLM_DATA_POLICY"] = "nous portal, checked 2026-11-29"
            self.assertEqual(L.card_ctx(ctx)["focus"], "我私人的关注点")
        finally:
            os.environ.pop("V2O_LLM_DATA_POLICY", None)
            if old is not None:
                os.environ["V2O_LLM_DATA_POLICY"] = old

    def test_local_path_not_sent(self):
        ctx = {"title": "t", "channel": "c", "work": "/Users/someone/.cache/v2o/x"}
        self.assertNotIn("work", L.card_ctx(ctx))
        self.assertEqual(L.card_ctx(ctx)["title"], "t")


if __name__ == "__main__":
    unittest.main()
