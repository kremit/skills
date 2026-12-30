"""Small JSON-over-HTTP helper with a clean error type.

Caller supplies headers (including auth) so this stays provider-agnostic.
"""
import json
import urllib.error
import urllib.parse
import urllib.request


class HTTPError(Exception):
    def __init__(self, code, reason, body, headers):
        self.code = code
        self.reason = reason
        self.body = body
        self.headers = dict(headers) if headers else {}
        super().__init__(f"{code} {reason}: {body[:500]}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn any 3xx into an HTTPError instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)


def http_json(method, url, *, headers=None, body=None, query=None, timeout=30,
              follow_redirects=False):
    """Send a JSON request and return parsed JSON (or {} on empty 2xx).

    Raises HTTPError for any non-2xx response, including a 3xx: redirects are
    refused by default because urllib forwards headers such as Authorization
    to the new host. Pass follow_redirects=True only for an API known to need it.
    """
    if query:
        url = url + "?" + urllib.parse.urlencode(query, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None and not (headers and "Content-Type" in headers):
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        opener = (urllib.request.urlopen if follow_redirects
                  else _NO_REDIRECT_OPENER.open)
        with opener(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        body_text = e.read().decode(errors="replace")
        raise HTTPError(e.code, e.reason, body_text, e.headers) from None
