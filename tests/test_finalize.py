#!/usr/bin/env python3
"""C5 frontmatter 归脚本 + C6 原子写入（M2）

- 确定字段 source/channel/published/duration/created/type 由 ctx.json 覆盖，模型写错的被纠正
- 标题/别名含 " : 换行 # [ 时写出合法 YAML，读回一致（有无 PyYAML 都成立）
- 笔记 + Canvas 是一个事务：第二个文件写失败 → 第一个回滚、无 .tmp 残留；覆盖已有文件失败时旧内容还原
"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, f"{SKILL}/scripts")
import v2o_finalize as F  # noqa: E402

FIX = f"{SKILL}/tests/fixture"
CTX = json.load(open(f"{FIX}/ctx.json", encoding="utf-8"))
GOOD = open(f"{FIX}/good_note.md", encoding="utf-8").read()


def no_yaml():
    return mock.patch.dict(sys.modules, {"yaml": None})  # import yaml → ImportError



def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def _write(p, text):
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)

class Frontmatter(unittest.TestCase):
    def bad_note(self):
        return (GOOD.replace('channel: "测试频道"', 'channel: "模型抄错的频道"')
                    .replace('source: "https://www.youtube.com/watch?v=TESTVID0001"', 'source: "https://example.com/x"')
                    .replace("created: 2026-11-28", "created: 2025-01-01")
                    .replace("type: video-note", "type: note"))

    def test_fixed_fields_overridden(self):
        for ctxm in (no_yaml(), mock.patch.dict(os.environ)):
            with ctxm:
                note, changed = F.normalize_frontmatter(self.bad_note(), CTX)
                fm, err = F.parse_frontmatter(note)
                self.assertIsNone(err)
                self.assertEqual(fm["channel"], "测试频道")
                self.assertEqual(fm["source"], CTX["url"])
                self.assertEqual(str(fm["created"]), CTX["today"])
                self.assertEqual(fm["type"], "video-note")
                self.assertEqual(set(changed), {"channel", "source", "created", "type"})

    def test_good_note_untouched_semantics(self):
        note, changed = F.normalize_frontmatter(GOOD, CTX)
        self.assertEqual(changed, [])
        self.assertEqual(note.split("\n---\n", 1)[1], GOOD.split("\n---\n", 1)[1])  # 正文不动
        fm, _ = F.parse_frontmatter(note)
        self.assertEqual(fm["tags"], ["视频笔记", "蜜蜂", "动物行为", "通信"])
        self.assertEqual(fm["status"], "待复习")
        self.assertIn('canvas: ""', note)

    def test_missing_fixed_field_added(self):
        note, changed = F.normalize_frontmatter(GOOD.replace('duration: "06:00"\n', ""), CTX)
        self.assertIn("duration", changed)
        self.assertEqual(F.parse_frontmatter(note)[0]["duration"], "06:00")

    def test_tricky_title_roundtrip(self):
        t = '他说"你好": 第一行\n第二行 #标签 [[链接]]'
        for ctxm in (no_yaml(), mock.patch.dict(os.environ)):
            with ctxm:
                fm, err = F.parse_frontmatter(f"---\ntitle: {F.yq(t)}\naliases: {F.ylist([t, 'b: c'])}\n---\n正文")
                self.assertIsNone(err)
                self.assertEqual(fm["title"], t)
                self.assertEqual(fm["aliases"], [t, "b: c"])

    def test_broken_model_yaml_repaired(self):
        note = GOOD.replace('title: "蜜蜂舞蹈：把方向和距离编进动作的语言"', 'title: "他说"你好": 测试"')
        try:
            import yaml  # noqa: F401  前提只在有 PyYAML 时成立；没有时走宽松解析，坏 YAML 也读得出
            self.assertIsNotNone(F.parse_frontmatter(note)[1])  # 模型原稿 YAML 是坏的
        except ImportError:
            pass
        for ctxm in (no_yaml(), mock.patch.dict(os.environ)):  # 有无 PyYAML 两种环境都要修好
            with ctxm:
                fixed, _ = F.normalize_frontmatter(note, CTX)
                fm, err = F.parse_frontmatter(fixed)
                self.assertIsNone(err)
                self.assertEqual(fm["title"], '他说"你好": 测试')


class AtomicPair(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.a, self.b = f"{self.d}/n.md", f"{self.d}/n.canvas"

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def fail_second(self):
        real, n = os.replace, [0]

        def rp(src, dst):
            n[0] += 1
            if n[0] == 2:
                raise OSError("磁盘满（注入）")
            return real(src, dst)
        return mock.patch.object(F.os, "replace", rp)

    def test_ok(self):
        F.atomic_pair([(self.a, "A"), (self.b, "B")])
        self.assertEqual(_read(self.a), "A")
        self.assertEqual(sorted(os.listdir(self.d)), ["n.canvas", "n.md"])

    def test_second_fails_rolls_back_new(self):
        with self.fail_second(), self.assertRaises(OSError):
            F.atomic_pair([(self.a, "A"), (self.b, "B")])
        self.assertEqual(os.listdir(self.d), [])  # 第一个删掉，.tmp 全清

    def test_second_fails_restores_old(self):
        _write(self.a, "OLD")
        with self.fail_second(), self.assertRaises(OSError):
            F.atomic_pair([(self.a, "NEW"), (self.b, "B")])
        self.assertEqual(_read(self.a), "OLD")
        self.assertEqual(os.listdir(self.d), ["n.md"])


class FinalizeMain(unittest.TestCase):
    """真跑 v2o_finalize.py：模型抄错 channel，写进 vault 的笔记被纠正；写入失败时 vault 不留半套"""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.vault, self.W = f"{self.d}/vault", f"{self.d}/W"
        os.makedirs(self.vault); os.makedirs(self.W)
        with open(f"{self.W}/ctx.json", "w", encoding="utf-8") as f:
            json.dump(CTX, f, ensure_ascii=False)
        shutil.copy(f"{FIX}/good_canvas.json", f"{self.W}/canvas_spec.json")
        with open(f"{self.W}/note.md", "w", encoding="utf-8") as f:
            f.write(GOOD.replace('channel: "测试频道"', 'channel: "错的"'))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("V2O_")}
        self.env.update(V2O_VAULT=self.vault, V2O_DEDUPE_DIR=self.vault)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_channel_corrected_in_vault(self):
        p = subprocess.run([sys.executable, f"{SKILL}/scripts/v2o_finalize.py", self.W], env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)
        with open(res["note"], encoding="utf-8") as f:
            fm, err = F.parse_frontmatter(f.read())
        self.assertIsNone(err)
        self.assertEqual(fm["channel"], "测试频道")
        self.assertIn("channel", p.stderr)
        self.assertTrue(os.path.exists(res["canvas"]))
        self.assertFalse([f for f in os.listdir(self.vault) if f.endswith(".tmp")])


if __name__ == "__main__":
    unittest.main()
