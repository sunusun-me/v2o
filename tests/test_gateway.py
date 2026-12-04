#!/usr/bin/env python3
"""v2o_gateway：存活判定、status 退出码；canary 在网关离线时不跑 bench（不联网、不花额度）"""
import http.server, os, socket, subprocess, sys, threading, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
import v2o_gateway as G  # noqa: E402


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


NO_PORTS = unittest.skipIf(os.environ.get("V2O_TEST_NO_PORTS") == "1", "本机不能绑定本地端口（run_all 探测）")

NEWAPI = b'{"success": true, "message": "", "data": {"system_name": "New API", "version": "v1"}}'


class Srv:
    def __init__(self, code, body=NEWAPI):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(code); self.end_headers(); self.wfile.write(body)
            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


class Gateway(unittest.TestCase):
    @NO_PORTS
    def test_newapi_shape_is_alive(self):
        s = Srv(200); self.addCleanup(s.srv.shutdown)
        self.assertEqual(G.check(f"http://127.0.0.1:{s.port}/v1", timeout=2), "ok")

    @NO_PORTS
    def test_other_service_on_port_is_foreign(self):  # 第六轮 #9：端口被别的服务占用不算在线
        for code, body in ((200, b"{}"), (200, b"<html>hi</html>"), (404, b"not found"), (500, NEWAPI)):
            s = Srv(code, body); self.addCleanup(s.srv.shutdown)
            self.assertEqual(G.check(f"http://127.0.0.1:{s.port}/v1", timeout=2), "foreign", (code, body))
            self.assertIn("不是 new-api", G.why_down(f"http://127.0.0.1:{s.port}/v1"))

    @NO_PORTS
    def test_refused_is_down(self):
        self.assertFalse(G.alive(f"http://127.0.0.1:{free_port()}/v1", timeout=2))

    def test_root_strips_path(self):
        self.assertEqual(G.root("http://127.0.0.1:3002/v1"), "http://127.0.0.1:3002")

    def run_script(self, script, *args, base):
        env = dict(os.environ, V2O_LLM_BASE=base, V2O_CACHE=os.path.join(HERE, "_nonexistent_cache"))
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args], env=env,
                              capture_output=True, text=True, timeout=30)

    @NO_PORTS
    def test_status_exit_codes(self):
        s = Srv(200); self.addCleanup(s.srv.shutdown)
        up = self.run_script("v2o_gateway.py", "status", base=f"http://127.0.0.1:{s.port}/v1")
        self.assertEqual(up.returncode, 0); self.assertIn("在线", up.stdout)
        down = self.run_script("v2o_gateway.py", "status", base=f"http://127.0.0.1:{free_port()}/v1")
        self.assertEqual(down.returncode, 6); self.assertIn("v2o gateway start", down.stdout)
        self.assertIn("数据政策：未记录", down.stdout)

    @NO_PORTS
    def test_start_when_alive_does_nothing(self):
        s = Srv(200); self.addCleanup(s.srv.shutdown)
        p = self.run_script("v2o_gateway.py", "start", base=f"http://127.0.0.1:{s.port}/v1")
        self.assertEqual(p.returncode, 0); self.assertIn("不用启动", p.stdout)

    def test_stop_without_job_does_nothing(self):
        env = dict(os.environ, V2O_GATEWAY_JOB="v2o-test-nojob-xyz")
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "v2o_gateway.py"), "stop"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0); self.assertIn("不动", p.stdout)

    @NO_PORTS
    def test_canary_refuses_when_down(self):
        p = self.run_script("v2o_canary.py", "run", base=f"http://127.0.0.1:{free_port()}/v1")
        self.assertEqual(p.returncode, 6)
        self.assertIn("canary 没有运行", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(HERE, "_nonexistent_cache")))


if __name__ == "__main__":
    unittest.main()
