#!/usr/bin/env python3
"""退出码登记表 references/exit_codes.tsv 与脚本里写死的退出码一致（第五轮评审 #8）"""
import glob, os, re, unittest

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAT = {".py": re.compile(r"sys\.exit\((\d+)\)|\bdie\((\d+)|\breturn (\d+)\s*$", re.M),
       "": re.compile(r"(?:^|[;&|{ ])exit (\d+)\b", re.M)}


def table():
    rows = set()
    for line in open(f"{SKILL}/references/exit_codes.tsv", encoding="utf-8"):
        if line.strip() and not line.startswith("#"):
            f, code, *_ = line.rstrip("\n").split("\t")
            rows.add((f, int(code)))
    return rows


class ExitCodes(unittest.TestCase):
    def test_every_literal_registered(self):
        reg = table()
        files = ["bin/v2o"] + [os.path.relpath(p, SKILL) for p in glob.glob(f"{SKILL}/scripts/*.py")]
        missing = []
        for rel in files:
            text = open(f"{SKILL}/{rel}", encoding="utf-8").read()
            rx = PAT[".py"] if rel.endswith(".py") else PAT[""]
            for m in rx.finditer(text):
                n = int(next(g for g in m.groups() if g))
                if m.group(0).lstrip().startswith("return") and not rel.endswith("v2o_gateway.py"):
                    continue  # 只有 v2o_gateway 的 return 值就是退出码
                if ("*", n) not in reg and (rel, n) not in reg:
                    missing.append(f"{rel}: {n}")
        self.assertEqual(missing, [], "退出码没登记进 references/exit_codes.tsv")

    def test_run_mapping_registered(self):
        text = open(f"{SKILL}/scripts/v2o_run.py", encoding="utf-8").read()
        m = re.search(r'sys\.exit\(\{([^}]*)\}\.get\(r\.status, (\d+)\)\)', text)
        codes = {int(x) for x in re.findall(r":\s*(\d+)", m.group(1))} | {int(m.group(2))}
        reg = table()
        self.assertEqual({c for c in codes if ("*", c) not in reg and ("scripts/v2o_run.py", c) not in reg}, set())

    def test_table_entries_still_used(self):  # 登记了但代码里已经没有的，提醒删掉
        stale = []
        for f, n in table():
            if f == "*" or n in (0, 1, 2):
                continue
            text = open(f"{SKILL}/{f}", encoding="utf-8").read()
            if not re.search(rf"(?<!\d){n}(?!\d)", text):
                stale.append(f"{f}: {n}")
        self.assertEqual(stale, [])


if __name__ == "__main__":
    unittest.main()
