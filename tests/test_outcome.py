#!/usr/bin/env python3
"""结果信号：快照后识别 没动 / 小改 / 大改 / 改名 / 挪了 / 删了 / status 变了；rate（不联网）"""
import json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_outcome as O  # noqa: E402

NOTE = ('---\ntitle: "T"\nsource: "https://www.youtube.com/watch?v=abc"\nstatus: 待复习\n---\n\n'
        + "\n".join(f"第 {i} 行知识点内容" for i in range(40)) + "\n")


class Outcome(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.root, self.cache = f"{self.d}/vault", f"{self.d}/cache"
        os.makedirs(f"{self.root}/n2o"); os.makedirs(f"{self.cache}/youtube-abc")
        self.old = (O.ROOT, O.CACHE, O.LOG, O.SNAPS)
        O.ROOT, O.CACHE, O.LOG, O.SNAPS = self.root, self.cache, f"{self.cache}/outcome.jsonl", f"{self.cache}/outcome"
        self.note = f"{self.root}/n2o/2026-11-29 笔记.md"
        open(self.note, "w", encoding="utf-8").write(NOTE)
        json.dump({"note": self.note, "name": "2026-11-29 笔记", "dry_run": False},
                  open(f"{self.cache}/youtube-abc/result.json", "w"))
        O.snap(f"{self.cache}/youtube-abc")
        self.rec = O.load()[-1]

    def tearDown(self):
        O.ROOT, O.CACHE, O.LOG, O.SNAPS = self.old

    def test_untouched(self):
        self.assertEqual(O.state(self.rec)[0], "untouched")

    def test_small_and_big_edit(self):
        open(self.note, "a", encoding="utf-8").write("我加的一行\n")
        s, n = O.state(self.rec)
        self.assertEqual(s, "edited"); self.assertIn("改动", n)
        open(self.note, "w", encoding="utf-8").write(NOTE.split("---\n\n")[0] + "---\n\n全部重写\n")
        self.assertEqual(O.state(self.rec)[0], "big_edit")

    def test_status_change_and_move(self):
        os.makedirs(f"{self.root}/归档")
        open(f"{self.root}/归档/2026-11-29 笔记.md", "w", encoding="utf-8").write(NOTE.replace("待复习", "已复习"))
        os.remove(self.note)
        s, n = O.state(self.rec)
        self.assertIn("挪到 归档", n); self.assertIn("status 待复习 → 已复习", n)

    def test_rename_found_by_source(self):
        os.rename(self.note, f"{self.root}/n2o/新名字.md")
        self.assertIn("改名为「新名字」", O.state(self.rec)[1])

    def test_inbox_mention_is_not_the_note(self):  # 收件箱里出现同一链接不能当成笔记
        open(f"{self.root}/videos.md", "w", encoding="utf-8").write("- https://www.youtube.com/watch?v=abc\n")
        os.remove(self.note)
        self.assertEqual(O.state(self.rec)[0], "deleted")

    def test_deleted(self):
        os.remove(self.note)
        self.assertEqual(O.state(self.rec)[0], "deleted")
        self.assertIn("删了", O.report())

    def test_rate(self):
        self.assertEqual(O.rate("笔记", "bad", "太浅"), 0)
        self.assertIn("bad：2026-11-29 笔记  太浅", O.report())
        self.assertEqual(O.rate("不存在", "good"), 1)
        self.assertEqual(O.rate("笔记", "meh"), 2)

    def test_snap_never_raises(self):
        O.snap(f"{self.d}/nope")  # 没有 result.json：只打印，不抛


if __name__ == "__main__":
    unittest.main()
