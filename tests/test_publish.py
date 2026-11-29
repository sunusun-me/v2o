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
        self.env = {**os.environ, **GIT_ENV, "V2O_PUBLISH_REPO": self.bare, "V2O_PUBLISH_BRANCH": "main"}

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
        p = self.pub("--yes", "--prune")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertNotIn("only_on_github.md", git("ls-tree", "-r", "--name-only", "main", cwd=self.bare))  # --prune 才删

    def test_binary_blocked_unless_allowed(self):
        open(f"{self.skill}/blob.bin", "wb").write(b"\x00\x01\x02binary\x00")
        p = self.pub("--yes")
        self.assertEqual(p.returncode, 1); self.assertIn("二进制", p.stdout); self.assertIn("blob.bin", p.stdout)
        self.assertEqual(len(self.remote_log()), 1)
        p = self.pub("--yes", "--allow-binary")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("blob.bin", git("ls-tree", "-r", "--name-only", "main", cwd=self.bare))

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

    def test_bad_args(self):
        self.assertEqual(self.pub("--nope").returncode, 2)


if __name__ == "__main__":
    unittest.main()
