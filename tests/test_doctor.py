#!/usr/bin/env python3
"""v2o_doctor：缺依赖、key 权限过宽、vault 不可写、网关不通，以及全部正常（不联网、不碰真实 HOME）"""
import http.server, os, socket, sys, tempfile, threading, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import v2o_doctor as D  # noqa: E402

NEWAPI = b'{"success": true, "data": {"system_name": "New API"}}'


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


def fake_gateway(test):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(NEWAPI)
        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close); test.addCleanup(srv.shutdown)
    return f"http://127.0.0.1:{srv.server_address[1]}/v1"


class Doctor(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.vault = os.path.join(self.d, "vault"); os.makedirs(f"{self.vault}/_inbox")
        self.kf = os.path.join(self.d, "llm.key")
        with open(self.kf, "w") as f:
            f.write("sk-test")
        os.chmod(self.kf, 0o600)

    def tearDown(self):
        os.chmod(self.vault, 0o700)

    def cfg(self, **kw):
        c = {"vault": self.vault, "inbox": f"{self.vault}/_inbox/videos.md", "key": "", "key_file": self.kf,
             "cookies": "", "base": f"http://127.0.0.1:{free_port()}/v1", "timeout": 1.0}
        c.update(kw); return c

    def test_missing_rg_is_fatal(self):
        ok, msg, fatal = D.check_bin("rg", True, which=lambda n: None)
        self.assertFalse(ok); self.assertTrue(fatal); self.assertIn("ripgrep", msg)

    def test_missing_claude_is_warning_only(self):
        res = D.run_checks(self.cfg(base=fake_gateway(self)), which=lambda n: None if n == "claude" else "/x/" + n)
        self.assertEqual([m for ok, m, f in res if not ok and f], [])
        self.assertTrue(any("claude" in m and not ok and not f for ok, m, f in res))

    def test_key_file_644_rejected_without_leaking(self):
        os.chmod(self.kf, 0o644)
        ok, msg, fatal = D.check_key("", self.kf)
        self.assertFalse(ok); self.assertIn("chmod 600", msg); self.assertNotIn("sk-test", msg)

    def test_key_missing_and_env_key(self):
        self.assertFalse(D.check_key("", self.kf + ".nope")[0])
        ok, msg, _ = D.check_key("sk-env", self.kf + ".nope")
        self.assertTrue(ok); self.assertNotIn("sk-env", msg)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root 无视目录权限")
    def test_vault_not_writable(self):
        os.chmod(self.vault, 0o500)
        ok, msg, fatal = D.check_vault(self.vault)
        self.assertFalse(ok); self.assertIn("不可写", msg)
        self.assertFalse(D.check_vault(self.vault + "-missing")[0])

    def test_gateway_unreachable(self):
        ok, msg, fatal = D.check_gateway(f"http://127.0.0.1:{free_port()}/v1", timeout=1.0)
        self.assertFalse(ok); self.assertTrue(fatal); self.assertIn("连不上", msg)

    def test_cookies_and_inbox(self):
        self.assertFalse(D.check_cookies(os.path.join(self.d, "nope.txt"))[0])
        self.assertTrue(D.check_cookies("")[0])
        self.assertFalse(D.check_inbox(os.path.join(self.d, "no/dir/videos.md"))[0])

    def test_all_good(self):
        res = D.run_checks(self.cfg(base=fake_gateway(self)), which=lambda n: "/x/" + n)
        self.assertTrue(all(ok for ok, _, _ in res), [m for ok, m, _ in res if not ok])

    def test_config_defaults_match_bin(self):
        c = D.config({"HOME": "/h"})
        self.assertEqual(c["vault"], "/h/Documents/Obsidian")
        self.assertEqual(c["inbox"], "/h/Documents/Obsidian/_inbox/videos.md")
        self.assertEqual(c["key_file"], "/h/.config/v2o/llm.key")
        self.assertEqual(c["base"], "http://127.0.0.1:3002/v1")


if __name__ == "__main__":
    unittest.main()
