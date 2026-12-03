#!/usr/bin/env python3
"""v2o review 的测试：pack 脱敏与限长、save 存档/台账/工单卡、stats。不联网、不碰剪贴板。运行: python3 tests/test_review.py"""
import os as _os
for _k in [k for k in _os.environ if k.startswith("V2O_")]:  # 测试在出厂默认下跑，不受本机 config.sh 影响
    _os.environ.pop(_k)
import io, json, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_review as R  # noqa: E402

REVIEW = """前面是一段引言，不该算建议。
## 总评
整体扎实。

## 评分
| 维度 | 分数 | 依据 |
|---|---|---|
| 正确性 | 4 | scripts/v2o_run.py:120 |
| 测试 | 3 | tests/ |

## 最值得改的 5 件事
先说明一下排序依据。
1. 把重试抽成函数 —— scripts/v2o_llm.py:88
2. **补并发测试** —— tests/test_run.py
3、README 加英文版

## 应该保留的设计
- 脚本做确定性的事
"""


def run(fn, *a):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = fn(*a)
    return rc, buf.getvalue()


class Pack(unittest.TestCase):
    def test_redact(self):
        home = "/" + "Users/alice/Documents/x.md"
        key = "s" + "k-" + "A" * 24
        out, n = R.redact(f"路径 {home} 密钥 {key} 正常 v2o_run.py")
        self.assertIn("~/Documents/x.md", out)
        self.assertNotIn("alice", out)
        self.assertIn("[已脱敏]", out)
        self.assertNotIn(key, out)
        self.assertIn("v2o_run.py", out)
        self.assertEqual(n, 2)

    def test_pack_caps_length_and_reports_missing(self):
        text, rows = R.build_pack(["README.md", "scripts/v2o_run.py", "no/such.py"], 6000)
        self.assertLessEqual(len(text), 6000 + 300)  # 上限附近（截断说明有少量余量）
        self.assertTrue(text.startswith(open(R.PROMPT, encoding="utf-8").read().strip()[:20]))
        names = [r[0] for r in rows]
        self.assertIn("README.md", names)
        if "no/such.py" in names:
            self.assertEqual([r for r in rows if r[0] == "no/such.py"][0][1], 0)
        self.assertIn("已截断", text)


class Save(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="v2o-review-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.a, self.b = f"{self.d}/a.md", f"{self.d}/b.md"
        open(self.a, "w").write(REVIEW)
        open(self.b, "w").write(REVIEW.replace("整体扎实", "一般").replace("| 4 |", "| 2 |"))
        os.environ["V2O_REVIEW_DIR"] = f"{self.d}/reviews"
        self.addCleanup(os.environ.pop, "V2O_REVIEW_DIR", None)
        self.addCleanup(os.environ.pop, "V2O_REVIEW_INBOX", None)

    def save(self, vote, **kw):
        args = ["save", "--a", self.a, "--b", self.b, "--model-a", "model-x", "--model-b", "model-y",
                "--vote", vote, "--date", "2026-12-03"]
        return run(R.main, args)

    def test_parsers(self):
        self.assertEqual(R.scores(REVIEW), [4.0, 3.0])
        sg = R.suggestions(REVIEW)
        self.assertEqual(len(sg), 3)
        self.assertTrue(sg[0].startswith("把重试抽成函数"))
        self.assertNotIn("引言", " ".join(sg))
        self.assertNotIn("排序依据", " ".join(sg))

    def test_save_archive_ledger_and_card(self):
        os.environ["V2O_REVIEW_INBOX"] = f"{self.d}/inbox"
        rc, out = self.save("A")
        self.assertEqual(rc, 0)
        arch = f"{self.d}/reviews/v2o-arena-2026-12-03.md"
        self.assertTrue(os.path.exists(arch))
        body = open(arch, encoding="utf-8").read()
        self.assertIn("winner: model-x", body)
        self.assertIn("## 评审 B · model-y", body)
        row = json.loads(open(f"{self.d}/reviews/reviews.jsonl").read().splitlines()[-1])
        self.assertEqual((row["vote"], row["winner"], row["avg_a"], row["n_sugg_a"]), ("A", "model-x", 3.5, 3))
        cards = os.listdir(f"{self.d}/inbox")
        self.assertEqual(len(cards), 1)
        card = open(f"{self.d}/inbox/{cards[0]}", encoding="utf-8").read()
        self.assertIn("to: Kerr", card)
        self.assertIn("来自 model-x", card)
        self.assertNotIn("来自 model-y", card)  # 只取胜方
        # 同一天再存一次不覆盖
        self.save("B")
        self.assertTrue(os.path.exists(f"{self.d}/reviews/v2o-arena-2026-12-03-2.md"))

    def test_tie_takes_both_bad_makes_no_card(self):
        os.environ["V2O_REVIEW_INBOX"] = f"{self.d}/inbox"
        self.save("tie")
        card = open(f"{self.d}/inbox/{os.listdir(self.d + '/inbox')[0]}", encoding="utf-8").read()
        self.assertIn("来自 model-x", card)
        self.assertIn("来自 model-y", card)
        shutil.rmtree(f"{self.d}/inbox")
        self.save("bad")
        self.assertFalse(os.path.exists(f"{self.d}/inbox"))

    def test_no_inbox_no_card_and_identical_rejected(self):
        rc, out = self.save("A")
        self.assertNotIn("工单卡", out)
        open(self.b, "w").write(REVIEW)
        with self.assertRaises(SystemExit):
            self.save("A")

    def test_stats(self):
        self.save("A")
        self.save("A")
        rc, out = run(R.main, ["stats"])
        lines = [l for l in out.splitlines() if l.startswith("model-")]
        self.assertTrue(lines[0].startswith("model-x"))  # 胜率高的排前面
        self.assertIn("100%", lines[0])


class Evidence(unittest.TestCase):
    def test_refs_checked_against_real_files(self):
        n = len(open(os.path.join(R.SKILL, "scripts", "v2o_run.py"), encoding="utf-8").read().splitlines())
        text = (f"见 scripts/v2o_run.py:10 和 scripts/v2o_run.py:{n + 50}；"
                "又见 scripts/nope.py:3；README.md：1；v2o_llm.py:5-8；重复 scripts/v2o_run.py:10")
        ok, total, bad = R.evidence(text)
        self.assertEqual(total, 5)  # 重复的只算一次
        self.assertEqual(ok, 3)     # v2o_run.py:10、README.md：1、v2o_llm.py:5-8（只写文件名也能找到）
        self.assertTrue(any("nope.py" in b and "不存在" in b for b in bad))
        self.assertTrue(any("只有" in b for b in bad))

    def test_archive_has_verify_and_claude_slot(self):
        d = tempfile.mkdtemp(prefix="v2o-review-ev-"); self.addCleanup(shutil.rmtree, d, True)
        open(f"{d}/a.md", "w").write(REVIEW); open(f"{d}/b.md", "w").write(REVIEW + "\n另见 scripts/ghost.py:1")
        os.environ["V2O_REVIEW_DIR"] = f"{d}/r"; self.addCleanup(os.environ.pop, "V2O_REVIEW_DIR", None)
        rc, out = run(R.main, ["save", "--a", f"{d}/a.md", "--b", f"{d}/b.md", "--model-a", "x", "--model-b", "y",
                               "--vote", "A", "--date", "2026-12-03"])
        body = open(f"{d}/r/v2o-arena-2026-12-03.md", encoding="utf-8").read()
        self.assertIn("## 证据核验", body)
        self.assertIn("ghost.py", body)
        self.assertIn("## Claude 判读", body)
        self.assertIn("证据核验：A", out)
        row = json.loads(open(f"{d}/r/reviews.jsonl").read().splitlines()[-1])
        self.assertEqual(row["evidence_b"][1] - row["evidence_a"][1], 1)


class Paste(unittest.TestCase):
    """粘贴多行：一次性到达也要全部收下（2026-12-03 实测：旧版 input() 只收第一行，其余行漏进 zsh）"""
    def test_multiline_paste_through_pipe(self):
        r, w = os.pipe()
        os.write(w, REVIEW.encode("utf-8")); os.close(w)
        with os.fdopen(r) as f:
            buf = io.StringIO()
            with redirect_stdout(buf):
                got = R.read_block("A", stream=f, wait=0.2)
        self.assertEqual(got, REVIEW)
        self.assertGreater(len(got.splitlines()), 10)

    def test_stringio_fallback(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            got = R.read_block("A", stream=io.StringIO("第一行\n第二行\n"))
        self.assertEqual(got, "第一行\n第二行\n")


class EvidenceFunc(unittest.TestCase):
    def test_function_refs(self):
        ok, total, bad = R.evidence("见 `scripts/v2o_run.py:claude_env()` 与 `scripts/v2o_llm.py:vault_names()/vault_hits()`，"
                                    "以及 `scripts/v2o_llm.py:BENCH_RESULTS`、`scripts/v2o_run.py:no_such_func()`")
        self.assertEqual((ok, total), (4, 5))
        self.assertTrue(any("no_such_func" in b for b in bad))


PAGE = """New Chat
Leaderboard
Today
你是一位资深的软件工程评审，评审一个开源命令行工具 v2o。（侧栏里的会话标题，被截断）

Terms of Use
你是一位资深的软件工程评审，评审一个开源命令行工具 v2o。下面附有它的 README
left-model-1

总评
左边的总评。

评分
维度\t分数\t依据
正确性与健壮性\t4\tscripts/v2o_run.py:claude_env()
最值得改的 5 件事
左一：加白名单
左二：写 Quickstart
需要作者确认
是否串行？

right-model-2.5-high



Thought for 12 seconds

先想想。总评
这是思考里的草稿，不该进存档。
总评
右边的总评。

评分
维度\t分数\t依据
测试\t3\ttests/
最值得改的 5 件事
右一：去重
你是一位资深的软件工程评审，评审一个开源命令行工具 v2o。下面附有它的 README（题目全文再次出现）
## 总评
"""


class Page(unittest.TestCase):
    """Arena 整页复制：自动切出两份回答与模型名、去掉思考过程、还原 markdown（2026-12-03 曾因手工复制把 A/B 贴反）"""
    def test_parse_page(self):
        P = R.parse_page(PAGE)
        self.assertEqual([m for m, _, _ in P], ["left-model-1", "right-model-2.5-high"])
        left, right = P[0][1], P[1][1]
        self.assertIn("左边的总评", left); self.assertNotIn("右边", left)
        self.assertIn("右边的总评", right); self.assertNotIn("草稿", right)
        self.assertEqual(P[1][2], "已去掉思考过程")
        self.assertEqual(R.scores(left), [4.0])
        self.assertEqual(len(R.suggestions(left)), 2)
        self.assertNotIn("题目全文", right)

    def test_save_from_page(self):
        d = tempfile.mkdtemp(prefix="v2o-review-page-"); self.addCleanup(shutil.rmtree, d, True)
        open(f"{d}/page.txt", "w").write(PAGE)
        os.environ["V2O_REVIEW_DIR"] = f"{d}/r"; self.addCleanup(os.environ.pop, "V2O_REVIEW_DIR", None)
        rc, out = run(R.main, ["save", "--page", f"{d}/page.txt", "--vote", "A", "--date", "2026-12-03"])
        row = json.loads(open(f"{d}/r/reviews.jsonl").read().splitlines()[-1])
        self.assertEqual((row["model_a"], row["model_b"], row["winner"]), ("left-model-1", "right-model-2.5-high", "left-model-1"))

    def test_unrecognized_page(self):
        self.assertEqual(R.parse_page("随便一段文字\nfoo\nbar"), [])


class PageGrouped(unittest.TestCase):
    def test_multiline_items_grouped(self):
        lines = ["最值得改的 5 件事", "修 A", "问题：x", "证据：scripts/v2o_run.py:run()", "改动量：小",
                 "修 B", "问题：y", "预计改动量：中", "应该保留的设计", "好设计"]
        md = R._page_md(lines)
        self.assertEqual(len(R.suggestions(md)), 2)
        self.assertIn("1. 修 A", md); self.assertIn("2. 修 B", md)


class EvidenceMore(unittest.TestCase):
    def test_blank_line_and_de_form(self):
        lines = open(os.path.join(R.SKILL, "SKILL.md"), encoding="utf-8").read().splitlines()
        blank = next(i for i, l in enumerate(lines, 1) if not l.strip())
        full = next(i for i, l in enumerate(lines, 1) if l.strip())
        ok, total, bad = R.evidence(f"见 SKILL.md:{blank} 和 SKILL.md:{full}；v2o_run.py 的 process() 与 v2o_run.py 的 nope_fn()")
        self.assertEqual((ok, total), (2, 4))
        self.assertTrue(any("空行" in b for b in bad))
        self.assertTrue(any("nope_fn" in b for b in bad))


class PageNames(unittest.TestCase):
    """模型名带大写/空格/括号、侧栏有多条同名会话、材料里有 try: 之类代码行（2026-12-03 第 4 轮）"""
    def test_structural_split(self):
        page = (PAGE.replace("left-model-1", "Claude Opus 5.5 (thinking)").replace("right-model-2.5-high", "GPT-6 Luna Max")
                .replace("Today\n", "Today\n" + "你是一位资深的软件工程评审，评审一个开源命令行工具 v2o。\n\n" * 4, 1)
                + "\ntry:\n    pass\nexcept:\n    pass\n")
        P = R.parse_page(page)
        self.assertEqual([m for m, _, _ in P], ["Claude Opus 5.5 (thinking)", "GPT-6 Luna Max"])
        self.assertIn("左边的总评", P[0][1]); self.assertIn("右边的总评", P[1][1])


class PackLineNumbers(unittest.TestCase):
    def test_numbered(self):
        text, rows = R.build_pack(["scripts/v2o_run.py"], 400_000)
        body = text.split("## 文件：scripts/v2o_run.py")[1]
        src = open(os.path.join(R.SKILL, "scripts", "v2o_run.py"), encoding="utf-8").read().splitlines()
        # 第 10 行的行号前缀和原文对得上
        self.assertIn(f" 10| {src[9]}", body)


if __name__ == "__main__":
    unittest.main()
