#!/usr/bin/env python3
"""v2o_lint 事实锚定（ground）的单元测试。运行: python3 tests/test_lint.py"""
import json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from v2o_finalize import unsafe_content  # noqa: E402
from v2o_lint import cites, fix_title, ground, kp_chars_median, snap_cites, under  # noqa: E402

CTX = {"title": "Spanda Kārikā 精读", "channel": "snowsir", "description": ""}


def toks(note_body, transcript, ctx=CTX):
    note = "---\ntitle: x\n---\n" + note_body
    return [t for t, _ in ground(note, transcript, ctx)]


class Ground(unittest.TestCase):
    # 评审反例 1：子串比较让 100 混进 1000
    def test_number_not_substring(self):
        self.assertIn("100万", "".join(toks("- 用户规模 100 万人", "[00:01] 用户规模1000万人")).replace(" ", ""))

    def test_year_dot_month_matches_cn_date(self):  # 2026-12-03：「2026.1」↔「2026年1月」
        self.assertEqual(toks("- 排列从 2026.1 持续到 2027.7", "[00:01] 这次排列从2026年1月持续到2027年7月左右"), [])
        self.assertIn("2026.1", toks("- 排列从 2026.1 开始", "[00:01] 这次排列明年开始"))

    # 评审反例 2：中文数字
    def test_chinese_numeral_matches_arabic(self):
        self.assertEqual(toks("- 每月成本 4000 美元", "[00:01] 每月成本四千美元"), [])

    def test_wan_unit(self):
        self.assertEqual(toks("- 收入 1.5 万", "[00:01] 收入一万五千"), [])
        self.assertEqual(toks("- 收入 15000", "[00:01] 收入1.5万"), [])

    def test_thousands_separator(self):
        self.assertEqual(toks("- 毛利 15000 美元", "[00:01] 毛利15,000美元"), [])

    # 评审反例 3：补充行里的近形人名（巴丰特 → 巴菲特）
    def test_near_form_name_in_supplement_line(self):
        tr = "[00:01] 巴丰特是国际清算银行的首席执行官。\n[00:30] 失去巴丰特的传输。\n[01:00] 巴丰特还会回来吗"
        self.assertIn("巴菲特", toks("- （补充）巴菲特并非国际清算银行负责人。", tr))

    def test_supplement_line_otherwise_skipped(self):
        self.assertEqual(toks("- （补充）这与 Kahneman 1979 年的研究一致。", "[00:01] 讲决策"), [])

    # A/B 评测暴露的误报
    def test_channel_from_metadata_not_flagged(self):
        self.assertEqual(toks("> snowsir · 1:06:12", "[00:01] 大家好"), [])

    def test_diacritics_word_not_split(self):
        self.assertEqual(toks("- 《Spanda Kārikā》是核心著作", "[00:01] Spanda Karika 是核心著作"), [])

    def test_latin_word_boundary(self):  # 字幕里有 Tantric，不代表 Tant 也在
        self.assertIn("Tant", toks("- Tant 是缩写", "[00:01] Tantric practice"))

    # 第二轮回归（30 篇 A/B 笔记）暴露的误报
    def test_traditional_units(self):
        self.assertEqual(toks("- 700 亿参数模型", "[00:01] 700 億參數的模型"), [])

    def test_k_suffix_and_omitted_k(self):
        self.assertEqual(toks("- 上月约 14,000 美元", "[00:01] it was 14k actually"), [])
        self.assertEqual(toks("- 本月 15700 美元", "[00:01] like 15.7 and then"), [])

    def test_camel_case_split(self):
        self.assertEqual(toks("| TikTokLive | 直播拍卖 |", "[00:01] TikTok live auctions"), [])

    def test_already_marked_unverified_skips_near_form(self):
        tr = "[00:01] 古哈特定律\n[00:02] 古哈特说\n[00:03] 古哈特"
        self.assertEqual(toks("- 古德哈特定律（待核实）", tr), [])

    def test_unverified_elsewhere_in_line_still_checks_name(self):  # Haiku 实例：行尾的待核实说的是别的事
        tr = "[00:01] 巴丰特是国际清算银行的首席执行官\n[00:30] 失去巴丰特的传输"
        self.assertIn("巴菲特", toks("- （补充）巴菲特（Warren Buffett）并非该行首席执行官；字幕所指人物及该机构现任负责人待核实。", tr))

    def test_b_unit_on_note_side(self):
        self.assertEqual(toks("- 训练 70B 模型", "[00:01] 700 億參數的模型"), [])

    def test_platform_name_and_k_unit(self):
        self.assertEqual(toks("- 对自己的 YouTube 频道而言", "[00:01] 观看次数"), [])
        self.assertEqual(toks("- 本月已到 15.7K", "[00:01] like 15.7 and then"), [])

    def test_unverified_in_same_clause_far_away(self):
        tr = "[00:01] 古哈特定律\n[00:02] 古哈特说"
        self.assertEqual(toks("- 古德哈特定律（字幕作「故哈特/古哈特/哈古特」，待核实）：指标", tr), [])

    def test_near_form_not_cut_from_known_word(self):  # 回放暴露：克什米尔|密 被截成「米尔密」
        tr = "[00:01] 克什米尔出了很多学者\n[00:02] 克什米尔出土\n[00:03] 米尔斯说\n[00:04] 米尔斯又说"
        self.assertEqual(toks("- 克什米尔密教的传承", tr), [])


LINES = [(t, f"第{t}秒的内容") for t in range(0, 1200, 60)] + [(300, "成本 4000 美元"), (310, "用 Python 写")]
LINES.sort()
TR = "\n".join(f"[{t // 60:02d}:{t % 60:02d}] {x}" for t, x in LINES)


def cite_flags(body):
    c, st = cites("---\ntitle: x\n---\n" + body, TR, LINES)
    return st


class Cites(unittest.TestCase):  # 第二轮评审 #4：引用时间戳造假 / 错位
    def test_exact_line_start_ok(self):
        st = cite_flags("- **[[成本]]**：约 4000 美元，用 Python 实现 [05:00]\n")
        self.assertEqual((st["cite_bad"], st["misplaced"]), (0, 0))

    def test_shifted_timestamp_flagged(self):  # +37 秒：不是任何字幕行首
        self.assertEqual(cite_flags("- **[[成本]]**：约 4000 美元 [05:37]\n")["cite_bad"], 1)

    def test_small_offset_tolerated(self):  # 差 2 秒不影响跳转
        self.assertEqual(cite_flags("- **[[成本]]**：约 4000 美元 [04:58]\n")["cite_bad"], 0)

    def test_misplaced_anchor_flagged(self):  # 锚点在 05:00，却引了 15:00
        st = cite_flags("- **[[成本]]**：约 4000 美元，用 Python 实现 [15:00]\n")
        self.assertEqual(st["misplaced"], 1)

    def test_evidence_a_few_minutes_later_ok(self):  # 引话题开始 02:00，依据在 05:00（后 3 分钟内）
        st = cite_flags("- **[[成本]]**：话题开始 [02:00]\n  - 依据/例子：约 4000 美元，用 Python 实现\n")
        self.assertEqual(st["misplaced"], 0)


L30 = [(t, f"第{t}秒") for t in range(0, 1800, 60)]
TR30 = "\n".join(f"[{t // 60:02d}:00] {x}" for t, x in L30)


SUB = ("  - 依据/例子：讲者用一个具体的实验和两组对照数据说明这个论点成立的原因与过程\n"
       "  - 适用条件与局限：只在样本足够大时成立，小样本和极端情况下结论可能反转需要谨慎\n")


def note30(times, deep=True):
    return "---\ntitle: x\n---\n" + "".join(f"- **[[点{i}]]**：内容 [{t // 60:02d}:00]\n" + (SUB if deep else "")
                                            for i, t in enumerate(times))


class Coverage(unittest.TestCase):  # 阶段 D：用 37 篇 Claude 笔记定标的覆盖与知识点下限
    def test_full_note_passes(self):
        issues, _, st = under(note30(range(0, 1800, 110)), TR30, L30, 1800)  # 17 个知识点、均匀分布
        self.assertEqual(issues, [])

    def test_back_half_removed_flagged(self):
        issues, mat, st = under(note30(range(0, 900, 55)), TR30, L30, 1800)
        self.assertTrue(st["thin"] or st["big_gaps"])
        self.assertTrue(mat)  # 附了补写材料

    def test_every_other_removed_flagged_by_kp_floor(self):  # 30 分钟下限 min(25, 14+1.5, 30) = 15
        issues, _, st = under(note30(range(0, 1800, 220)), TR30, L30, 1800)
        self.assertEqual(st["kp_short"], 1)
        self.assertEqual(st["need_kp"], 15)

    def test_shallow_points_flagged(self):  # 第三轮 C：数量够、分布匀，但每个知识点只有标题一句
        issues, _, st = under(note30(range(0, 1800, 110), deep=False), TR30, L30, 1800)
        self.assertEqual((st["kp_short"], st["thin"], st["big_gaps"]), (0, [], []))
        self.assertEqual(st["kp_shallow"], 1)
        self.assertIn("依据/例子", issues[-1])

    def test_kp_chars_median_ignores_timestamps(self):
        # 「-**[[甲]]**：一二三」14 字、「-**乙**：四五」9 字（链接里的 URL 随时间戳一起去掉）
        self.assertEqual(kp_chars_median("- **[[甲]]**：一二三 [01:00](https://x.com/?t=60)\n- **乙**：四五 [02:00]\n"), 11.5)
        self.assertIsNone(kp_chars_median("- **甲**：没有时间戳的块不计\n"))


def narr(title, disclaimer=True):
    d = "（以下均为琼斯的说法，不是已核实事实）\n" if disclaimer else ""
    return f'---\ntitle: "{title}"\naliases: ["x"]\n---\n\n# {title}\n\n## 核心论点\n{d}1. 某说法 [01:00]\n'


class FixTitle(unittest.TestCase):  # 叙事类标题统一以「叙事拆解」结尾（实测 hy4 只有 3/7 合规）
    def check(self, old, new):
        note, ch = fix_title(narr(old))
        self.assertEqual(ch, (old, new))
        self.assertIn(f'title: "{new}"', note)
        self.assertIn(f"\n# {new}\n", note)

    def test_trailing_narrative(self):
        self.check("地球守卫与外星寄生体：阿罗巴·琼斯说法中的全球控制叙事", "地球守卫与外星寄生体：阿罗巴·琼斯说法中的全球控制叙事拆解")

    def test_said_summary(self):
        self.check("星体投射与数字控制国家：阿罗巴·琼斯阵营的说法整理", "星体投射与数字控制国家：阿罗巴·琼斯阵营说法的叙事拆解")

    def test_full_account(self):
        self.check("星体投射组织地球守卫叙事：全球控制与外星入侵的完整说法", "星体投射组织地球守卫叙事：全球控制与外星入侵说法的叙事拆解")

    def test_plain_title_appended(self):
        self.check("撒旦接收器：星体投射小组战报", "撒旦接收器：星体投射小组战报的叙事拆解")

    def test_already_ok_or_not_narrative_untouched(self):
        for t in ("撒旦接收器：琼斯说法的叙事拆解", "地球守卫叙事拆解：撒旦接收器与全球控制叙事"):
            ok = narr(t)
            self.assertEqual(fix_title(ok), (ok, None))
        biz = narr("低启动成本转售生意：从 70 美元到月销 1.5 万美元", disclaimer=False)
        self.assertEqual(fix_title(biz), (biz, None))



class Unsafe(unittest.TestCase):
    """finalize 可执行内容白名单（R12031105 第 1 条）。"""
    BAD = {
        "dataviewjs": "```dataviewjs\ndv.list([1])\n```",
        "dataview": "```dataview\nLIST FROM #x\n```",
        "templater": "今天是 <% tp.date.now() %>",
        "script": "<script>alert(1)</script>",
        "iframe": '<iframe src="https://x.y"></iframe>',
        "javascript": "[点我](javascript:alert(1))",
        "onerror": '<img src=x onerror=alert(1)>',
        "dv_inline": "共 `= this.file.size` 字节",
    }

    def test_each_blocked(self):
        for k, txt in self.BAD.items():
            with self.subTest(k):
                self.assertTrue(unsafe_content("# t\n\n" + txt + "\n"), k)

    def test_plain_code_ok(self):
        ok = "讲 HTML：\n```html\n<script src=a.js></script>\n<iframe></iframe>\n```\n行内 `<script>` 和 `javascript:` 也只是文本。\n- 普通知识点 [[概念]]"
        self.assertEqual(unsafe_content(ok), [])

    def test_line_number_reported(self):
        self.assertIn("第 3 行", unsafe_content("a\nb\n<script>\n")[0])


class Snap(unittest.TestCase):  # 2026-12-03：nemotron-550b 编时间戳 [01:50]，字幕里最近的是 [01:37]
    LINES = [(97, "a"), (140, "b"), (3600 + 125, "c")]

    def test_snaps_within_tol(self):
        n, mv = snap_cites("---\ntitle: x\n---\n- **甲** [01:50] 说明", self.LINES, tol=30)
        self.assertIn("[01:37]", n); self.assertEqual(mv, [("01:50", "01:37")])

    def test_leaves_far_and_close(self):  # ≤5 秒本来就算对；超出 tol 不动，留给 cites 报
        body = "---\ntitle: x\n---\n[01:39] 与 [05:00]"
        n, mv = snap_cites(body, self.LINES, tol=30)
        self.assertEqual(n, body); self.assertEqual(mv, [])

    def test_hour_format_and_link(self):
        n, _ = snap_cites("[1:02:20](https://youtu.be/x?t=3740) 尾", self.LINES, tol=30)
        self.assertEqual(n, "[1:02:05](https://youtu.be/x?t=3725) 尾")

    def test_frontmatter_untouched_and_cites_clean(self):
        note = "---\ntitle: \"[01:50]\"\n---\n- **甲** [01:50] 说明"
        n, _ = snap_cites(note, self.LINES, tol=30)
        self.assertTrue(n.startswith("---\ntitle: \"[01:50]\""))
        self.assertEqual(cites(n, "", self.LINES)[0], [])

if __name__ == "__main__":
    unittest.main(verbosity=2)
