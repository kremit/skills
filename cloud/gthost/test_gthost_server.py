"""Unit tests for gthost_server.py. HTTP is mocked; nothing leaves the host.

Run: python3 -m unittest discover -s cloud/gthost -v
"""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gthost_server as g

PUBLIC = "test-public-key"
PRIVATE = "test-private-key-do-not-print"


class FakeAPI:
    """Stands in for http_json and records every call."""

    def __init__(self):
        self.calls = []
        self.follow = []
        self.currency = "USD"
        self.total = 6
        self.term = {"id": 21, "months": 0, "days": 1}
        self.balance = 20
        self.servers = [{"server_id": 9, "order_id": 100}]
        self.status = {"status": "active", "date_expired": None}
        self.error = None

    def __call__(self, method, url, *, headers=None, body=None, query=None,
                 timeout=30, follow_redirects=False):
        self.calls.append((method, url, headers or {}, body))
        self.follow.append(follow_redirects)
        if self.error:
            raise self.error
        path = urllib.parse.urlsplit(url).path
        if path == "/api/forsale2":
            return {
                "total": 1,
                "account": {"balance": self.balance},
                "servers": [{
                    "id": 531, "name": "FRA-TEST", "price": 5,
                    "region": {"id": 4, "name": "Frankfurt (DE)"},
                    "pricing": {"currency": self.currency, "total": self.total,
                                "billing_term": self.term},
                }],
            }
        if path == "/api/server/os-options":
            return {"items": [{"id": 94, "name": "Ubuntu 24.04"}]}
        if path == "/api/server":
            return self.servers
        if path.startswith("/api/order/status/"):
            return self.status
        return {"result": True}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # clear=True also removes CLAUDECODE when an agent runs the tests
        env = mock.patch.dict(os.environ, {
            "GTHOST_PUBLIC_KEY": PUBLIC,
            "GTHOST_PRIVATE_KEY": PRIVATE,
            "XDG_STATE_HOME": str(self.tmp),
            "CLOUDLIB_TTL_MANIFEST": str(self.tmp / "manifest.json"),
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.api = FakeAPI()
        patcher = mock.patch.object(g, "http_json", self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv, tty=False, answer=None):
        """Return (exit code or message, output). answer(phrase) types a reply."""
        out = io.StringIO()
        out.isatty = lambda: tty
        stdin = mock.Mock()
        stdin.isatty.return_value = tty

        def fake_input(prompt=""):
            line = [x for x in out.getvalue().splitlines()
                    if x.startswith("Type this exactly")][-1]
            phrase = line.split(": ", 1)[1]
            return answer(phrase) if answer else ""

        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch.object(sys, "stdin", stdin), \
                mock.patch("builtins.input", fake_input):
            try:
                g.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def make_quote(self):
        code, out = self.run_cli("quote", "--id", "531", "--os-id", "94",
                                 "--days", "1", "--max-total", "7")
        self.assertEqual(code, 0, out)
        return g.REFERENCE_RE.search(out).group()

    def quote_path(self, ref):
        return g.quote_dir() / f"{ref}.json"

    def assert_only_gets(self):
        for method, url, _, body in self.api.calls:
            self.assertEqual(method, "GET")
            self.assertIsNone(body)
            self.assertNotIn("/order/buy", url)
        self.assertNotIn(True, self.api.follow)

    def edit_quote(self, ref, change):
        path = self.quote_path(ref)
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))


class AuthTests(Base):
    def test_token_claims_and_signature(self):
        token = g.sign_token("GET", "/api/vps", "page_size=-1", "",
                             PUBLIC, PRIVATE, now=1000)
        head, claims, sig = token.split(".")

        def decode(part):
            return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

        self.assertEqual(json.loads(decode(head)),
                         {"alg": "HS256", "typ": "JWT", "kid": PUBLIC})
        c = json.loads(decode(claims))
        self.assertEqual((c["iat"], c["exp"], c["m"], c["p"]),
                         (1000, 1060, "GET", "/api/vps"))
        self.assertEqual(c["qh"], hashlib.sha256(b"page_size=-1").hexdigest())
        self.assertEqual(c["bh"], hashlib.sha256(b"").hexdigest())
        self.assertRegex(c["jti"], r"^[A-Za-z0-9_-]{16,64}$")
        want = hmac.new(PRIVATE.encode(), f"{head}.{claims}".encode(),
                        hashlib.sha256).digest()
        self.assertEqual(decode(sig), want)

    def test_signed_query_matches_sent_query(self):
        g.api_get("/forsale2", {"region": [3, 4], "currency": "USD"})
        _, url, headers, _ = self.api.calls[0]
        claims = headers["Authorization"].split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
        sent = urllib.parse.urlsplit(url).query
        self.assertEqual(sent, "region=3&region=4&currency=USD")
        self.assertEqual(c["qh"], hashlib.sha256(sent.encode()).hexdigest())
        self.assertEqual(c["p"], "/api/forsale2")

    def test_no_keys_means_unsigned_public_catalog(self):
        del os.environ["GTHOST_PUBLIC_KEY"], os.environ["GTHOST_PRIVATE_KEY"]
        code, out = self.run_cli("catalog")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Authorization", self.api.calls[0][2])

    def test_missing_keys_stops_before_request(self):
        del os.environ["GTHOST_PUBLIC_KEY"], os.environ["GTHOST_PRIVATE_KEY"]
        code, _ = self.run_cli("list")
        self.assertIn("must be set", code)
        self.assertEqual(self.api.calls, [])

    def test_errors_are_redacted(self):
        body = f"bad key {PRIVATE} {PUBLIC} eyJhbGci.eyJpYXQi.c2ln"
        self.api.error = g.HTTPError(403, "Forbidden", body, {})
        code, _ = self.run_cli("test")
        self.assertIn("403", code)
        for secret in (PRIVATE, PUBLIC, "eyJhbGci"):
            self.assertNotIn(secret, code)

    def test_key_cut_by_truncation_is_not_leaked(self):
        body = "x" * 490 + PRIVATE
        self.api.error = g.HTTPError(400, "Bad Request", body, {})
        code, _ = self.run_cli("test")
        self.assertNotIn(PRIVATE[:8], code)

    def test_allowlist_refuses_state_changing_requests(self):
        cases = (
            ("/server/power", {"server_id": 1, "server_action": "off"}),
            ("/server/ipmi/ip", {"server_id": 1, "request_new": 1}),
            ("/server/ipmi/credentials", {"server_id": 1}),
            ("/order/buy", None),
            ("/server/name", {"server_id": 1}),
        )
        for path, query in cases:
            with self.subTest(path=path), self.assertRaises(SystemExit):
                g.api_get(path, query)
        self.assertEqual(self.api.calls, [])

    def test_allowlist_refuses_lookalike_paths(self):
        for path in ("/server/../server/power", "/server/", "/server?x=1",
                     "/order/status/1/../../buy", "/order/status/-1",
                     "/order/status/١", "//server", "/SERVER"):
            with self.subTest(path=path), self.assertRaises(SystemExit):
                g.api_get(path)
        self.assertEqual(self.api.calls, [])

    def test_requests_never_follow_redirects(self):
        self.run_cli("list")
        self.run_cli("catalog", "--public")
        self.assertEqual(self.api.follow, [False, False])

    def test_redirect_is_reported_not_followed(self):
        self.api.error = g.HTTPError(302, "Found", "", {})
        code, _ = self.run_cli("test")
        self.assertIn("redirect refused", code)
        self.assertEqual(len(self.api.calls), 1)


class QuoteTests(Base):
    def test_quote_saves_private_file_with_tight_ceiling(self):
        ref = self.make_quote()
        path = self.quote_path(ref)
        data = json.loads(path.read_text())
        self.assertEqual(data["request"], {
            "id": 531, "os_id": 94, "billing_term_id": 21,
            "currency": "USD", "reference": ref, "max_total": 6})
        self.assertEqual(data["order_ids_before"], ["100"])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn(PRIVATE, path.read_text())
        self.assert_only_gets()

    def refuse(self, expected, *extra):
        code, _ = self.run_cli("quote", "--id", "531", "--os-id", "94", *extra)
        self.assertIn(expected, str(code))
        self.assertFalse(g.quote_dir().exists())

    def test_over_ceiling(self):
        self.refuse("above the ceiling", "--days", "1", "--max-total", "5.99")

    def test_non_finite_or_negative_ceiling(self):
        for bad in ("nan", "inf", "-1", "0", "abc"):
            with self.subTest(bad=bad):
                self.refuse("--max-total", "--days", "1", "--max-total", bad)

    def test_missing_total(self):
        self.api.total = None
        self.refuse("pricing.total", "--days", "1", "--max-total", "7")

    def test_api_prices_a_different_term(self):
        self.api.term = {"id": 1, "months": 1, "days": 0}
        self.refuse("different term", "--days", "1", "--max-total", "70")

    def test_long_terms_and_vps_daily_refused(self):
        for extra in (("--days", "11"), ("--months", "3"), ("--months", "12")):
            with self.subTest(extra=extra):
                code, out = self.run_cli(
                    "quote", "--id", "531", "--os-id", "94", *extra,
                    "--max-total", "999")
                self.assertEqual(code, 2)
                self.assertIn("invalid choice", out)
        with mock.patch.object(g, "human_terminal_problem", return_value=None):
            self.refuse("VPS have no daily", "--days", "1", "--vps",
                        "--allow-vps", "--max-total", "9")
        self.assertEqual(self.api.calls, [])

    def test_vps_off_by_default(self):
        self.refuse("digitalocean", "--months", "1", "--vps",
                    "--max-total", "9")
        self.assertEqual(self.api.calls, [])

    def test_vps_opt_in_needs_a_person(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            code, _ = self.run_cli("quote", "--id", "531", "--os-id", "94",
                                   "--months", "1", "--vps", "--allow-vps",
                                   "--max-total", "9", tty=True)
        self.assertIn("needs a person", code)
        self.assertEqual(self.api.calls, [])

    def test_vps_opt_in_by_person_quotes(self):
        self.api.term = {"id": 1, "months": 1, "days": 0}
        code, out = self.run_cli("quote", "--id", "531", "--os-id", "94",
                                 "--months", "1", "--vps", "--allow-vps",
                                 "--max-total", "9", tty=True)
        self.assertEqual(code, 0, out)
        self.assert_only_gets()

    def test_currency_mismatch(self):
        self.api.currency = "CAD"
        self.refuse("not USD", "--days", "1", "--max-total", "7")

    def test_other_term_unit_must_be_zero(self):
        self.api.term = {"id": 21, "months": 1, "days": 1}
        self.refuse("different term", "--days", "1", "--max-total", "7")

    def test_total_must_be_a_json_number(self):
        self.api.total = "6"
        self.refuse("not a number", "--days", "1", "--max-total", "7")

    def test_existing_quote_dir_is_tightened(self):
        g.quote_dir().mkdir(parents=True, mode=0o755)
        g.quote_dir().chmod(0o755)
        self.make_quote()
        self.assertEqual(stat.S_IMODE(g.quote_dir().stat().st_mode), 0o700)

    def test_unknown_os(self):
        code, _ = self.run_cli("quote", "--id", "531", "--os-id", "1",
                               "--days", "1", "--max-total", "7")
        self.assertIn("not offered", code)


class BuyTests(Base):
    def setUp(self):
        super().setUp()
        self.ref = self.make_quote()
        self.api.calls.clear()

    def execute(self, **kwargs):
        return self.run_cli("buy", "--quote", self.ref, "--execute",
                            "--max-total", "7", **kwargs)

    def test_dry_run_is_default_and_offline(self):
        code, out = self.run_cli("buy", "--quote", self.ref)
        self.assertEqual(code, 0, out)
        self.assertIn('"dry_run": true', out)
        self.assertIn("nothing was sent", out)
        self.assertNotIn(PRIVATE, out)
        self.assertEqual(self.api.calls, [])

    def test_execute_needs_ceiling(self):
        code, _ = self.run_cli("buy", "--quote", self.ref, "--execute", tty=True)
        self.assertIn("--max-total", code)
        self.assertEqual(self.api.calls, [])

    def test_agent_environment_refused_even_with_tty(self):
        for name in g.AGENT_ENV:
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: "1"}):
                code, _ = self.execute(tty=True, answer=lambda p: p)
                self.assertIn("refusing to order", code)
        self.assertEqual(self.api.calls, [])

    def test_no_tty_refused(self):
        code, _ = self.execute(tty=False, answer=lambda p: p)
        self.assertIn("interactive terminal", code)
        self.assertEqual(self.api.calls, [])

    def test_wrong_phrase_aborts(self):
        code, _ = self.execute(tty=True, answer=lambda p: "yes")
        self.assertIn("did not match", code)
        self.assert_only_gets()

    def test_approved_order_still_sends_nothing(self):
        code, out = self.execute(tty=True, answer=lambda p: p)
        self.assertEqual(code, g.EXIT_NOT_IMPLEMENTED, out)
        self.assertIn("Nothing was sent", out)
        self.assert_only_gets()

    def test_price_change_refused(self):
        self.api.total = 6.5
        code, _ = self.execute(tty=True, answer=lambda p: p)
        self.assertIn("changed since the quote", code)

    def test_expired_quote_refused(self):
        path = self.quote_path(self.ref)
        data = json.loads(path.read_text())
        data["expires_at"] = "2000-01-01T00:00:00+00:00"
        path.write_text(json.dumps(data))
        code, _ = self.execute(tty=True, answer=lambda p: p)
        self.assertIn("expired", code)
        self.assertEqual(self.api.calls, [])

    def test_edited_term_refused(self):
        path = self.quote_path(self.ref)
        data = json.loads(path.read_text())
        data["term"] = {"unit": "months", "length": 12}
        path.write_text(json.dumps(data))
        code, _ = self.run_cli("buy", "--quote", self.ref)
        self.assertIn("damaged or was edited", code)

    def test_ceiling_below_quote_refused(self):
        for extra in ((), ("--execute",)):
            with self.subTest(extra=extra):
                code, _ = self.run_cli("buy", "--quote", self.ref, *extra,
                                       "--max-total", "5.99", tty=True,
                                       answer=lambda p: p)
                self.assertIn("above the ceiling", code)
        self.assertEqual(self.api.calls, [])

    def test_extra_body_key_refused(self):
        self.edit_quote(self.ref, lambda d: d["request"].update(auto_renew=True))
        code, _ = self.run_cli("buy", "--quote", self.ref)
        self.assertIn("damaged or was edited", code)

    def test_wrong_field_types_refused(self):
        changes = (
            lambda d: d["request"].update(id="531"),
            lambda d: d["request"].update(billing_term_id=True),
            lambda d: d["request"].update(max_total="6"),
            lambda d: d["request"].update(currency="EUR"),
            lambda d: d["term"].update(length=True),
            lambda d: d.update(vps="yes"),
            lambda d: d.update(vps=True),
        )
        for i, change in enumerate(changes):
            with self.subTest(i=i):
                ref = self.make_quote()
                self.edit_quote(ref, change)
                code, _ = self.run_cli("buy", "--quote", ref)
                self.assertIn("damaged or was edited", code)

    def test_vps_quote_execute_needs_opt_in(self):
        self.api.term = {"id": 1, "months": 1, "days": 0}
        code, out = self.run_cli("quote", "--id", "531", "--os-id", "94",
                                 "--months", "1", "--vps", "--allow-vps",
                                 "--max-total", "9", tty=True)
        self.assertEqual(code, 0, out)
        ref = g.REFERENCE_RE.search(out).group()
        self.api.calls.clear()
        code, _ = self.run_cli("buy", "--quote", ref, "--execute",
                               "--max-total", "9", tty=True, answer=lambda p: p)
        self.assertIn("digitalocean", code)
        self.assertEqual(self.api.calls, [])

    def test_path_traversal_refused(self):
        code, _ = self.run_cli("buy", "--quote", "../../etc/passwd")
        self.assertIn("not a quote reference", code)


class AfterOrderTests(Base):
    def test_reconcile_finds_new_order(self):
        ref = self.make_quote()
        self.api.calls.clear()
        self.api.servers.append({"server_id": "531", "order_id": "101"})
        code, out = self.run_cli("reconcile", "--quote", ref)
        self.assertEqual(code, 0, out)
        self.assertIn("appears to have gone through", out)
        self.assert_only_gets()

    def test_reconcile_inconclusive_never_resends(self):
        ref = self.make_quote()
        self.api.calls.clear()
        code, out = self.run_cli("reconcile", "--quote", ref)
        self.assertEqual(code, g.EXIT_UNVERIFIED)
        self.assertIn("Do not re-send", out)
        self.assert_only_gets()

    def test_timeout_is_not_retried(self):
        self.api.error = TimeoutError("timed out")
        code, _ = self.run_cli("list")
        self.assertIn("timed out", code)
        self.assertEqual(len(self.api.calls), 1)

    def verify(self, expires_in, **kwargs):
        paid = datetime.now(timezone.utc) - timedelta(minutes=10)
        self.api.status = {"status": "active",
                           "date_expired": (paid + expires_in).isoformat()}
        return self.run_cli("verify-order", "101", "--days", "1",
                            "--paid-at", paid.isoformat(), **kwargs)

    def test_verify_flags_renewal(self):
        code, _ = self.verify(timedelta(days=2), tty=True, answer=lambda p: p)
        self.assertIn("ALERT", code)

    def test_verify_flags_shorter_term(self):
        paid = datetime.now(timezone.utc) - timedelta(minutes=10)
        self.api.status = {"status": "active",
                           "date_expired": (paid + timedelta(days=1)).isoformat()}
        code, _ = self.run_cli("verify-order", "101", "--months", "1",
                               "--paid-at", paid.isoformat(), tty=True,
                               answer=lambda p: p)
        self.assertIn("earlier than the bought term", code)
        self.assertEqual(g.manifest.list_entries(provider="gthost"), [])

    def test_verify_without_person_is_unverified(self):
        code, out = self.verify(timedelta(days=1))
        self.assertEqual(code, g.EXIT_UNVERIFIED, out)
        self.assertIn("UNVERIFIED", out)

    def test_verify_with_person_records_expiry_once(self):
        for _ in range(2):
            code, out = self.verify(timedelta(days=1), tty=True,
                                    answer=lambda p: p)
            self.assertEqual(code, 0, out)
        entries = g.manifest.list_entries(provider="gthost")
        self.assertEqual([e["instance_id"] for e in entries], ["101"])


class RedirectHelperTests(unittest.TestCase):
    """Real lib/cloud http_json against a loopback server."""

    def setUp(self):
        import http.server
        import threading
        seen = self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header("Location", "/target")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_no_redirect_raises_and_sends_nothing_onward(self):
        with self.assertRaises(g.HTTPError) as ctx:
            g.http_json("GET", self.base + "/start",
                        headers={"Authorization": "Bearer x"},
                        follow_redirects=False)
        self.assertEqual(ctx.exception.code, 302)
        self.assertEqual([p for p, _ in self.seen], ["/start"])

    def test_default_refuses_redirects(self):
        with self.assertRaises(g.HTTPError) as ctx:
            g.http_json("GET", self.base + "/start")
        self.assertEqual(ctx.exception.code, 302)
        self.assertEqual([p for p, _ in self.seen], ["/start"])

    def test_follows_when_asked(self):
        resp = g.http_json("GET", self.base + "/start", follow_redirects=True)
        self.assertEqual(resp, {"ok": True})
        self.assertEqual([p for p, _ in self.seen], ["/start", "/target"])


if __name__ == "__main__":
    unittest.main()
