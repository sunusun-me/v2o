#!/usr/bin/env python3
"""修订守卫 revise_ok 与双链裁剪 trim_links 的对抗测试。运行: python3 tests/test_guard.py"""
import json, os, re, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from v2o_lint import links, trim_links  # noqa: E402
from v2o_finalize import align_links  # noqa: E402
from v2o_llm import fix_canvas, hard_keep, revise_ok  # noqa: E402

FX = os.path.join(HERE, "fixture")
GOOD = open(f"{FX}/good_note.md").read()
# 草稿 = 好笔记 + 啰嗦问题（「补充」超过上限 15）
PAD = "\n".join(f"> - （补充）第 {i} 条重复的补充说明。" for i in range(20))
DRAFT = GOOD.replace("> - 机器蜂实验的细节待核实。", "> - 机器蜂实验的细节待核实。\n" + PAD)


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.W = tempfile.mkdtemp(prefix="v2o-guard-")
        for f in ("ctx.json", "transcript.md"):
            shutil.copy(f"{FX}/{f}", cls.W)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.W, True)

    def ok(self, edited):
        return revise_ok(self.W, DRAFT, edited)

    def test_legit_fix_accepted(self):
        good, g = self.ok(GOOD)
        self.assertTrue(good, g)

    def test_fix_but_drop_knowledge_point_rejected(self):
        edited = re.sub(r"^- \*\*\[\[机器蜂\]\]\*\*.*\n", "", GOOD, flags=re.M)
        self.assertFalse(self.ok(edited)[0])

    def test_fix_but_swap_knowledge_point_rejected(self):
        edited = GOOD.replace("**[[摇摆舞]]**：花在远处，摇摆时长代表距离", "**[[蜂蜜营养]]**：蜂蜜含多种糖")
        self.assertFalse(self.ok(edited)[0])

    def test_fix_but_change_number_rejected(self):  # 字幕说「五十米」，改成「八十米」
        self.assertFalse(self.ok(GOOD.replace("一般不到五十米", "一般不到八十米"))[0])

    def test_fix_round_dropping_half_timestamps_rejected(self):  # R12031121 第 4 条：修错轮也过硬保留
        ts = re.findall(r" \[\d{2}:\d{2}\]", GOOD)
        cut = GOOD
        for x in ts[::2]:
            cut = cut.replace(x, "", 1)
        self.assertFalse(hard_keep(self.W, GOOD, cut)[0])
        self.assertTrue(hard_keep(self.W, GOOD, GOOD.replace("待核实", "待核实（已标）"))[0])

    def test_fix_but_drop_timestamps_rejected(self):
        self.assertFalse(self.ok(GOOD.replace(" [01:30]", "").replace(" [02:30]", ""))[0])

    def test_no_fix_just_filler_rejected(self):
        edited = DRAFT.replace("## 相关笔记", "补充一些泛泛而谈的内容。\n\n## 相关笔记")
        self.assertFalse(self.ok(edited)[0])

    def test_fix_but_drop_links_rejected(self):
        edited = GOOD.replace("[[圆圈舞]]", "圆圈舞").replace("[[偏振光]]", "偏振光")
        self.assertFalse(self.ok(edited)[0])

    def test_coverage_fix_with_few_new_fact_flags_accepted(self):  # 回放暴露：补齐覆盖但带来新词被整体拒绝
        # 6 分钟视频知识点下限是 6；草稿删掉一个（5 个，覆盖问题 1），修订补一个并带进一个字幕里没有的英文词
        thin = GOOD.replace("- **[[偏振光]]**：阴天时判断太阳位置 [04:00]\n", "")
        fixed = thin.replace("- **[[气味]]**", "- **[[花蜜质量]]**：Nectar 越好跳舞越多 [05:00]\n- **[[气味]]**")
        good, g = revise_ok(self.W, thin, fixed)
        self.assertTrue(good, g)
        self.assertEqual(g["ground"], [0, 1])


class TrimLinks(unittest.TestCase):
    def test_under_cap_untouched(self):
        self.assertEqual(trim_links(GOOD), (GOOD, []))

    def test_all_titles_linked_still_trimmed(self):  # 实跑暴露：hy4 给 45 个知识点标题都加了链接
        many = "\n".join(f"- **[[概念{i}]]**：说明 [01:00]" for i in range(40))
        note = GOOD.replace("## 相关笔记", many + "\n\n## 相关笔记")
        new, dropped = trim_links(note, keep=["概念39"])
        self.assertLessEqual(len(links(new)), 25)
        self.assertIn("动物通信", links(new))   # 相关笔记优先
        self.assertIn("概念39", links(new))     # vault 已有笔记优先
        self.assertIn("- **概念38**：", new)     # 标题文字保留，只去掉链接

    def test_over_cap_trimmed_keeping_titles_and_related(self):
        extra = "\n".join(f"- 提到 [[杂项{i}]] 和 [[别名{i}|显示{i}]]" for i in range(20))
        note = GOOD.replace("## 相关笔记", extra + "\n\n## 相关笔记")
        new, dropped = trim_links(note)
        self.assertGreater(len(links(note)), 30)
        self.assertLessEqual(len(links(new)), 25)
        for keep in ("圆圈舞", "摇摆舞", "卡尔·冯·弗里希", "动物通信"):  # 知识点标题与「相关笔记」
            self.assertIn(keep, links(new))
        self.assertIn("显示19", new)  # 去掉 [[ ]] 时保留显示文字
        self.assertNotIn("[[别名19", new)
        self.assertTrue(new.startswith("---\n"))


class FixCanvas(unittest.TestCase):
    def test_caps_points_and_drops_dangling_relations(self):
        spec = {"sections": [{"key": "s1", "title": "大模块", "points": [{"key": f"p{i}", "text": "x"} for i in range(9)]},
                             {"key": "s2", "title": "B", "points": [{"key": "q1", "text": "y"}, {"key": "q2", "text": "z"}]}],
                "relations": [{"from": "p8", "to": "q1", "label": "导致"}, {"from": "p0", "to": "q2", "label": "支撑"}]}
        new, notes = fix_canvas(json.dumps(spec))
        d = json.loads(new)
        self.assertEqual(len(d["sections"][0]["points"]), 6)
        self.assertEqual(d["relations"], [{"from": "p0", "to": "q2", "label": "支撑"}])
        self.assertTrue(notes)

    def test_valid_untouched_and_bad_json_passthrough(self):
        cj = open(f"{FX}/good_canvas.json").read()
        self.assertEqual(fix_canvas(cj), (cj, []))
        self.assertEqual(fix_canvas("{bad"), ("{bad", []))



class AlignLinks(unittest.TestCase):  # R12031127 第 2 条
    NAMES = ["2026-10-05 斯坦福 CS329A 第 4 讲：Agent 如何变强", "Prompt Engineering"]

    def test_loose_match_rewritten_to_exact(self):
        n, k = align_links("见 [[prompt engineering]] 和 [[2026-10-05 斯坦福 CS329A 第4讲:Agent如何变强]]", self.NAMES)
        self.assertEqual(k, 2)
        self.assertIn("[[Prompt Engineering|prompt engineering]]", n)
        self.assertIn("[[2026-10-05 斯坦福 CS329A 第 4 讲：Agent 如何变强|", n)

    def test_exact_and_unknown_untouched(self):
        src = "[[Prompt Engineering]] [[全新概念]] [[Prompt Engineering#小节|别名]]"
        self.assertEqual(align_links(src, self.NAMES), (src, 0))

    def test_alias_kept(self):
        n, k = align_links("[[prompt  engineering|提示工程]]", self.NAMES)
        self.assertEqual((n, k), ("[[Prompt Engineering|提示工程]]", 1))

    def test_frontmatter_alias_aligned(self):  # C4：命中 aliases 对齐成确切笔记名，原文留作显示名
        n, k = align_links("用 [[rag]] 和 [[RAG|检索]]", self.NAMES, aliases={"RAG": "检索增强生成"})
        self.assertEqual((n, k), ("用 [[检索增强生成|rag]] 和 [[检索增强生成|检索]]", 2))

    def test_names_object_carries_aliases(self):  # finalize 调用 align_links(note, vault_note_names())
        from v2o_finalize import vault_note_names
        v = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, v, True)
        open(f"{v}/检索增强生成.md", "w", encoding="utf-8").write("---\naliases:\n  - RAG\n---\n")
        names = vault_note_names(v)
        self.assertEqual(list(names), ["检索增强生成"])
        self.assertEqual(align_links("[[RAG]]", names), ("[[检索增强生成|RAG]]", 1))

    def test_unmatched_default_keep(self):  # R12031127：概念节点默认不降级
        os.environ.pop("V2O_LINK_UNMATCHED", None)
        self.assertEqual(align_links("[[全新概念]]", self.NAMES), ("[[全新概念]]", 0))

    def test_unmatched_plain_mode(self):  # C4：可选模式，未命中降纯文本（别名形式降为别名）
        n, k = align_links("[[全新概念]]、[[未知|显示名]]、[[未知#节|节名]]、[[prompt engineering]]",
                           self.NAMES, unmatched="plain")
        self.assertEqual(n, "全新概念、显示名、节名、[[Prompt Engineering|prompt engineering]]")
        self.assertEqual(k, 4)
        os.environ["V2O_LINK_UNMATCHED"] = "plain"
        try:
            self.assertEqual(align_links("[[全新概念]]", self.NAMES), ("全新概念", 1))
        finally:
            os.environ.pop("V2O_LINK_UNMATCHED", None)

    def test_plain_mode_keeps_batch_links(self):  # r2o 总览↔模块互链（同批新建、vault 里还没有）不能被降
        note = "[[2026-12-03 v2o 源码解读]] 见 [[v2o · 模型链|模型链]]，另有 [[无关概念]]"
        keep = ["2026-12-03 v2o 源码解读", "v2o · 模型链"]
        n, k = align_links(note, self.NAMES, unmatched="plain", keep=keep)
        self.assertEqual(n, "[[2026-12-03 v2o 源码解读]] 见 [[v2o · 模型链|模型链]]，另有 无关概念")
        self.assertEqual(k, 1)

if __name__ == "__main__":
    unittest.main(verbosity=2)
