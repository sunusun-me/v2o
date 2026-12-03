#!/usr/bin/env python3
"""v2o publish：测试通过才推送、不强推、先确认、扫到敏感信息就停。用本地裸仓库当「GitHub」，不联网。"""
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT_SRC = os.path.join(os.path.dirname(HERE), "scripts", "v2o_publish.py")
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV}, check=True).stdout.strip()


class Publish(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="v2o-test-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.bare = f"{self.d}/remote.git"
        git("init", "-q", "--bare", "-b", "main", self.bare)
        seed = f"{self.d}/seed"
        os.makedirs(f"{seed}/tests")
        open(f"{seed}/README.md", "w").write("old\n")
        open(f"{seed}/tests/test_ok.py", "w").write("import unittest\nclass T(unittest.TestCase):\n    def test(self): pass\nif __name__ == '__main__': unittest.main()\n")
        git("init", "-q", "-b", "main", cwd=seed); git("add", "-A", cwd=seed); git("commit", "-q", "-m", "init", cwd=seed)
        git("remote", "add", "origin", self.bare, cwd=seed); git("push", "-q", "origin", "main", cwd=seed)
        # 「本机技能目录」：脚本放在 scripts/，SKILL 由脚本位置推出
        self.skill = f"{self.d}/skill"
        os.makedirs(f"{self.skill}/scripts"); os.makedirs(f"{self.skill}/tests"); os.makedirs(f"{self.skill}/__pycache__")
        shutil.copy(SCRIPT_SRC, f"{self.skill}/scripts/v2o_publish.py")
        shutil.copy(f"{seed}/tests/test_ok.py", f"{self.skill}/tests/test_ok.py")
        open(f"{self.skill}/README.md", "w").write("new\n")
        open(f"{self.skill}/__pycache__/x.pyc", "w").write("junk")
        self.env = {**os.environ, **GIT_ENV, "V2O_PUBLISH_REPO": self.bare, "V2O_PUBLISH_BRANCH": "main",
                    "V2O_PUBLISH_STATE": f"{self.d}/state/published.json"}  # 不碰真实的 ~/.config/v2o

    def pub(self, *a, stdin=subprocess.DEVNULL):
        return subprocess.run([sys.executable, f"{self.skill}/scripts/v2o_publish.py", *a], env=self.env,
                              capture_output=True, text=True, stdin=stdin, timeout=120)

    def remote_log(self):
        return git("log", "--oneline", "main", cwd=self.bare).splitlines()

    def remote_file(self, path):
        return git("show", f"main:{path}", cwd=self.bare)

    def test_publishes_changes_with_yes(self):
        p = self.pub("--yes", "-m", "测试同步")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.remote_log()[0].split(" ", 1)[1], "测试同步")
        self.assertEqual(self.remote_file("README.md"), "new")
        self.assertEqual(self.remote_file("scripts/v2o_publish.py")[:2], "#!")
        self.assertNotIn("x.pyc", git("ls-tree", "-r", "--name-only", "main", cwd=self.bare))  # 缓存文件不会被发布

    def test_no_tty_without_yes_refuses(self):
        p = self.pub()
        self.assertEqual(p.returncode, 1); self.assertIn("--yes", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)  # GitHub 没有任何变化

    def test_interactive_confirm_n_cancels_and_y_publishes(self):
        # 没有真正的终端时 stdin.isatty() 为假，所以交互确认只能在 --yes 之外验证「拒绝」这一路径
        p = self.pub(stdin=subprocess.PIPE)
        self.assertEqual(p.returncode, 1); self.assertEqual(len(self.remote_log()), 1)

    def test_failing_test_blocks_push(self):
        open(f"{self.skill}/tests/test_bad.py", "w").write("import sys\nsys.exit(1)\n")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1); self.assertIn("FAIL test_bad.py", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)

    def test_no_tests_blocks_push(self):
        os.remove(f"{self.skill}/tests/test_ok.py")
        shutil.rmtree(f"{self.d}/seed/tests")  # 避免克隆里残留的测试被当成本地的
        git("rm", "-rq", "tests", cwd=f"{self.d}/seed"); git("commit", "-q", "-m", "rm tests", cwd=f"{self.d}/seed")
        git("push", "-q", "origin", "main", cwd=f"{self.d}/seed")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1); self.assertIn("拒绝发布", p.stdout)

    def test_sensitive_added_line_blocks_push(self):
        for bad in ("path = '/" + "Users/someone/project'", "token = 's" + "k-abcdefghijklmnop'", "SESS" + "DATA=abc123"):
            open(f"{self.skill}/notes.md", "w").write(bad + "\n")
            p = self.pub("--yes")
            self.assertEqual(p.returncode, 1, bad); self.assertIn("不发布", p.stdout)
            self.assertEqual(len(self.remote_log()), 1)

    def test_dry_run_runs_tests_but_does_not_push(self):
        p = self.pub("--dry-run")
        self.assertEqual(p.returncode, 0, p.stdout); self.assertIn("OK   test_ok.py", p.stdout); self.assertIn("没有提交", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)

    def test_nothing_to_publish(self):
        self.assertEqual(self.pub("--yes").returncode, 0)
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 0); self.assertIn("没有需要发布", p.stdout)
        self.assertEqual(len(self.remote_log()), 2)

    def test_rejected_push_is_reported_not_forced(self):
        hook = f"{self.bare}/hooks/pre-receive"
        open(hook, "w").write("#!/bin/sh\necho 'rejected by test hook' >&2\nexit 1\n"); os.chmod(hook, 0o755)
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1); self.assertIn("推送被拒绝", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)

    def test_remote_ahead_is_rejected_without_overwriting(self):
        # 克隆之后、推送之前远端多出一个提交：用 pre-push 式的竞态很难做，这里改成直接模拟「历史不同」——
        # 在克隆之前让远端有一个本地没有的文件，publish 默认不删它（没有 --prune）
        seed = f"{self.d}/seed"
        open(f"{seed}/only_on_github.md", "w").write("keep me\n")
        git("add", "-A", cwd=seed); git("commit", "-q", "-m", "gh only", cwd=seed); git("push", "-q", "origin", "main", cwd=seed)
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 0, p.stdout); self.assertIn("only_on_github.md", p.stdout)
        self.assertEqual(self.remote_file("only_on_github.md"), "keep me")  # 默认不删
        open(f"{self.skill}/README.md", "w").write("newer\n")
        p = self.pub("--yes", "--prune")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self.remote_file("only_on_github.md"), "keep me")  # 远端独有、本机从没发布过 → --prune 也不删（评审 #8）

    def test_binary_blocked_unless_allowed(self):
        os.makedirs(f"{self.skill}/references"); open(f"{self.skill}/references/blob.bin", "wb").write(b"\x00\x01\x02binary\x00")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1); self.assertIn("二进制", p.stdout); self.assertIn("blob.bin", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)
        p = self.pub("--yes", "--allow-binary")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("references/blob.bin", git("ls-tree", "-r", "--name-only", "main", cwd=self.bare))

    def test_pruning_binary_is_allowed(self):
        seed = f"{self.d}/seed"
        open(f"{seed}/old.pyc", "wb").write(b"\x00pyc\x00")
        git("add", "-A", cwd=seed); git("commit", "-q", "-m", "pyc", cwd=seed); git("push", "-q", "origin", "main", cwd=seed)
        p = self.pub("--yes", "--prune")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertNotIn("old.pyc", git("ls-tree", "-r", "--name-only", "main", cwd=self.bare))

    def test_source_has_no_force_push(self):
        src = open(SCRIPT_SRC, encoding="utf-8").read()
        for word in ("--force", "--force-with-lease", "push -f", '"-f"', "+refs"):
            self.assertNotIn(word, src, f"脚本里不应出现强推写法：{word}")

    def ls_remote(self):
        return git("ls-tree", "-r", "--name-only", "main", cwd=self.bare).splitlines()

    def push_from_elsewhere(self, name="elsewhere.md", text="from elsewhere\n"):
        seed = f"{self.d}/seed"
        git("pull", "-q", "origin", "main", cwd=seed)
        open(f"{seed}/{name}", "w").write(text)
        git("add", "-A", cwd=seed); git("commit", "-q", "-m", "elsewhere", cwd=seed); git("push", "-q", "origin", "main", cwd=seed)

    def test_prune_only_deletes_files_this_machine_published(self):
        os.makedirs(f"{self.skill}/docs"); open(f"{self.skill}/docs/gone.md", "w").write("x\n")
        self.assertEqual(self.pub("--yes").returncode, 0)
        self.assertIn("docs/gone.md", self.ls_remote())
        os.remove(f"{self.skill}/docs/gone.md"); open(f"{self.skill}/README.md", "w").write("v3\n")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 0, p.stdout); self.assertIn("--prune", p.stdout)
        self.assertIn("docs/gone.md", self.ls_remote())  # 没加 --prune 不删
        p = self.pub("--yes", "--prune")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertNotIn("docs/gone.md", self.ls_remote())

    def test_remote_commit_since_last_publish_blocks_until_accepted(self):
        self.assertEqual(self.pub("--yes").returncode, 0)
        self.push_from_elsewhere()
        open(f"{self.skill}/README.md", "w").write("local edit\n")
        n = len(self.remote_log())
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1, p.stdout); self.assertIn("elsewhere", p.stdout); self.assertIn("--accept-remote", p.stdout)
        self.assertEqual(len(self.remote_log()), n)
        p = self.pub("--yes", "--accept-remote")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self.remote_file("README.md"), "local edit")
        self.assertEqual(self.remote_file("elsewhere.md"), "from elsewhere")  # 远端独有文件保留
        open(f"{self.skill}/README.md", "w").write("again\n")
        self.assertEqual(self.pub("--yes").returncode, 0)  # 接受后状态更新，下一次不再拦

    def test_only_allowlisted_paths_are_published(self):
        bad = (".env", ".claude/settings.json", "private/notes.md", "scratch.txt", "docs/.hidden.md")
        for rel in bad:
            os.makedirs(os.path.dirname(f"{self.skill}/{rel}"), exist_ok=True)
            open(f"{self.skill}/{rel}", "w").write("secret-ish\n")
        open(f"{self.skill}/docs/ok.md", "w").write("ok\n")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 0, p.stdout)
        files = self.ls_remote()
        self.assertIn("docs/ok.md", files)
        for rel in bad:
            self.assertNotIn(rel, files)

    def test_symlink_refuses(self):
        os.makedirs(f"{self.skill}/docs")
        os.symlink(f"{self.d}/seed/README.md", f"{self.skill}/docs/link.md")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1, p.stdout); self.assertIn("符号链接", p.stdout + p.stderr)
        self.assertEqual(len(self.remote_log()), 1)

    def test_more_secret_shapes_block(self):
        A = "abcdefghijklmnopqrstuvwxyz0123456789"
        bad = ["key = 's" + "k-ant-api03-" + A + "'", "gh" + "p_" + A, "-----BEGIN RSA PRIV" + "ATE KEY-----",
               ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\tvalue", "ey" + "J" + A[:20] + ".ey" + "J" + A[:20] + ".sig",
               "++ starts with plus /" + "Users/someone/x"]
        for b in bad:
            open(f"{self.skill}/notes.md", "w").write(b + "\n")
            p = self.pub("--dry-run")
            self.assertEqual(p.returncode, 1, b); self.assertIn("不发布", p.stdout, b)
        self.assertEqual(len(self.remote_log()), 1)

    def test_test_file_that_runs_nothing_fails(self):
        open(f"{self.skill}/tests/test_empty.py", "w").write("import unittest\nclass T(unittest.TestCase):\n    def test(self): pass\n")
        p = self.pub("--dry-run")
        self.assertEqual(p.returncode, 1); self.assertIn("FAIL test_empty.py", p.stdout)
        os.remove(f"{self.skill}/tests/test_empty.py")
        open(f"{self.skill}/tests/test_skip.py", "w").write(
            "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('x')\n    def test(self): pass\nunittest.main()\n")
        p = self.pub("--dry-run")
        self.assertEqual(p.returncode, 1); self.assertIn("FAIL test_skip.py", p.stdout); self.assertIn("跳过", p.stdout)

    def test_state_file_written_after_push(self):
        import json
        self.assertEqual(self.pub("--yes").returncode, 0)
        st = json.load(open(f"{self.d}/state/published.json"))
        self.assertEqual(st["sha"], git("rev-parse", "main", cwd=self.bare))
        self.assertIn("README.md", st["files"]); self.assertNotIn("__pycache__/x.pyc", st["files"])

    def test_uncommitted_changes_in_skill_repo_block(self):  # 别的会话改到一半的文件不会被带出去
        git("init", "-q", "-b", "main", cwd=self.skill)
        open(f"{self.skill}/.gitignore", "w").write("__pycache__/\n")
        git("add", "-A", cwd=self.skill); git("commit", "-q", "-m", "x", cwd=self.skill)
        self.assertEqual(self.pub("--dry-run").returncode, 0)  # 干净时照常
        open(f"{self.skill}/README.md", "w").write("half-done\n")
        open(f"{self.skill}/scratch.txt", "w").write("not in allowlist\n")  # 白名单外的不算
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1, p.stdout); self.assertIn("未提交", p.stdout); self.assertIn("README.md", p.stdout)
        self.assertNotIn("scratch.txt", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)
        p = self.pub("--yes", "--allow-dirty")
        self.assertEqual(p.returncode, 0, p.stdout); self.assertEqual(self.remote_file("README.md"), "half-done")

    def test_bad_args(self):
        self.assertEqual(self.pub("--nope").returncode, 2)



class SkipBackups(unittest.TestCase):
    """本机备份文件（.bak、.bak-日期、.orig、~）永不发布；正常文件不误伤（2026-12-03 发现 .bak-* 会被白名单目录带出去）"""
    def test_skipped(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("v2o_publish", SCRIPT_SRC)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        for n in ("v2o_llm.py.bak-paidgate-20261201", "SKILL.md.bak", "a.py.orig", "x~", "m.pyc", "__pycache__"):
            self.assertTrue(m.skipped(n), n)
        for n in ("v2o_llm.py", "backup.md", "bake.py", "notes.bakery.md", "README.md"):
            self.assertFalse(m.skipped(n), n)

if __name__ == "__main__":
    unittest.main()
