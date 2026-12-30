"""Tests for http_json redirect handling, against local HTTP servers only."""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cloud import HTTPError, http_json  # noqa: E402


class _Target(BaseHTTPRequestHandler):
    """Records the Authorization header of each request it gets."""

    seen = []

    def _reply(self):
        _Target.seen.append(self.headers.get("Authorization"))
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _reply

    def log_message(self, *args):
        pass


def _redirector(location, code):
    class _Redirect(BaseHTTPRequestHandler):
        def _reply(self):
            self.send_response(code)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = do_DELETE = _reply

        def log_message(self, *args):
            pass

    return _Redirect


def _serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class RedirectTests(unittest.TestCase):
    def setUp(self):
        _Target.seen = []
        self.target = _serve(_Target)
        # localhost vs 127.0.0.1 stands in for a different host.
        self.to = f"http://localhost:{self.target.server_port}/"
        self.servers = [self.target]

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()

    def _redirect_url(self, code):
        server = _serve(_redirector(self.to, code))
        self.servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/v2/droplets"

    def test_refuses_redirects_by_default(self):
        for method in ("GET", "POST", "DELETE"):
            for code in (301, 302, 307, 308):
                with self.subTest(method=method, code=code):
                    with self.assertRaises(HTTPError) as ctx:
                        http_json(method, self._redirect_url(code),
                                  headers={"Authorization": "Bearer secret"},
                                  body={"a": 1} if method == "POST" else None)
                    self.assertEqual(ctx.exception.code, code)
        self.assertEqual(_Target.seen, [], "nothing reached the other host")

    def test_follows_only_when_asked(self):
        out = http_json("GET", self._redirect_url(302),
                        headers={"Authorization": "Bearer secret"},
                        follow_redirects=True)
        self.assertEqual(out, {"ok": True})
        # This is the leak the default prevents.
        self.assertEqual(_Target.seen, ["Bearer secret"])


if __name__ == "__main__":
    unittest.main()
