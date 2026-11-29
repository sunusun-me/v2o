#!/usr/bin/env python3
"""退出码登记表 references/exit_codes.tsv 与代码一致（第五轮 #8；第六轮 #8 改用 ast，并要求动态退出码标注取值）

Python：sys.exit(...) / os._exit(...) / SystemExit(...)（含 raise）/ v2o_fetch 的 die(N, ...)。
  参数是整数常量 → 必须登记；没有参数 → 0；其他（变量、条件表达式、调用）→ 同一行必须有 `# exit: a,b`，取值都要登记。
bash（bin/v2o）：exit N 必须登记；exit 后面不是数字（$rc、"$x"）→ 同一行必须有 `# exit: a,b`。
"""
import ast, glob, os, re, unittest

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANN = re.compile(r"#\s*exit:\s*([\d,\s]+)")
EXITS = {"sys.exit", "os._exit", "SystemExit", "exit", "quit"}


def table():
    rows = set()
    for line in open(f"{SKILL}/references/exit_codes.tsv", encoding="utf-8"):
        if line.strip() and not line.startswith("#"):
            f, code, *_ = line.rstrip("\n").split("\t")
            rows.add((f, int(code)))
    return rows


def py_exits(rel, text):
    """→ [(行号, 取值列表 或 None 表示动态且没标注)]"""
    lines = text.split("\n")
    out = []
    for n in ast.walk(ast.parse(text)):
        if not isinstance(n, ast.Call):
            continue
        fn = ast.unparse(n.func)
        if fn not in EXITS and not (fn == "die" and rel.endswith("v2o_fetch.py")):
            continue
        a = n.args[0] if n.args else None
        if a is None:
            out.append((n.lineno, [0])); continue
        if isinstance(a, ast.Constant) and isinstance(a.value, int):
            out.append((n.lineno, [a.value])); continue
        if isinstance(a, ast.Constant) and isinstance(a.value, str):  # SystemExit("消息") 退出码 1
            out.append((n.lineno, [1])); continue
        m = ANN.search(lines[n.lineno - 1])
        out.append((n.lineno, [int(x) for x in m[1].replace(" ", "").split(",") if x] if m else None))
    return out


def sh_exits(text):
    out = []
    for i, line in enumerate(text.split("\n"), 1):
        code = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        for m in re.finditer(r"(?:^|[;&|{( ])exit(?:\s+([^\s;)}&|]+))?(?=$|[\s;)}&|])", code):
            arg = m.group(1)
            if arg is None:
                continue  # 裸 exit：沿用上一条命令的退出码，不单独登记
            if arg.isdigit():
                out.append((i, [int(arg)]))
            else:
                a = ANN.search(line)
                out.append((i, [int(x) for x in a[1].replace(" ", "").split(",") if x] if a else None))
    return out


def all_exits():
    res = []
    for p in sorted(glob.glob(f"{SKILL}/scripts/*.py")):
        rel = os.path.relpath(p, SKILL)
        res += [(rel, ln, v) for ln, v in py_exits(rel, open(p, encoding="utf-8").read())]
    res += [("bin/v2o", ln, v) for ln, v in sh_exits(open(f"{SKILL}/bin/v2o", encoding="utf-8").read())]
    return res


class ExitCodes(unittest.TestCase):
    def test_every_exit_registered_or_annotated(self):
        reg = table()
        bad = []
        for rel, ln, vals in all_exits():
            if vals is None:
                bad.append(f"{rel}:{ln} 动态退出码没有 `# exit:` 标注")
                continue
            bad += [f"{rel}:{ln} 退出码 {v} 未登记" for v in vals if ("*", v) not in reg and (rel, v) not in reg]
        self.assertEqual(bad, [])

    def test_table_entries_still_used(self):  # 登记了但代码里已经没有的，提醒删掉
        used = {(rel, v) for rel, _, vals in all_exits() for v in vals or []}
        stale = [f"{f}: {n}" for f, n in table() if f != "*" and (f, n) not in used]
        self.assertEqual(stale, [])

    def test_scanner_catches_tricky_forms(self):  # 评审列出的漏网写法
        src = ("import sys, os\nsys.exit(5 if x else 3)\nsys.exit(code)\nraise SystemExit(4)\nos._exit(9)\n"
               "sys.exit(rc or 2)  # exit: 0,2\n")
        got = py_exits("scripts/x.py", src)
        self.assertEqual(got, [(2, None), (3, None), (4, [4]), (5, [9]), (6, [0, 2])])
        sh = 'exit $rc\n(exit 4)\nexit "$x"  # exit: 1,3\n[ -z "$a" ] && exit 2\n'
        self.assertEqual(sh_exits(sh), [(1, None), (2, [4]), (3, [1, 3]), (4, [2])])


if __name__ == "__main__":
    unittest.main()
