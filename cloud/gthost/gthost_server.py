#!/usr/bin/env python3
"""GTHost server skill CLI: read-only commands plus dry-run ordering.

This version sends only GET requests to a read-only allowlist. It has no code
that can send POST /order/buy. Ordering stops at a printed request.

Deps: PyYAML (imported by lib/cloud), stdlib otherwise.
Auth: GTHOST_PUBLIC_KEY, GTHOST_PRIVATE_KEY (environment only).
Docs: https://cp.gthost.com/api/docs/
"""
import argparse
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from cloud import HTTPError, http_json, manifest, parse_ttl

HOST = "https://cp.gthost.com"
BASE_PATH = "/api"
PROVIDER = "gthost"

# Path pattern and allowed query keys. Some GTHost GETs change state
# (/server/power, request_new), so anything not listed here is refused.
READ_ONLY = (
    (r"/test", ()),
    (r"/forsale2", ("billing_term", "currency", "days", "months", "order",
                    "page", "page_size", "region", "sort", "vps")),
    (r"/server", ("server_id",)),
    (r"/server/os-options", ("id",)),
    (r"/server/ipmac-binding", ("server_id",)),
    (r"/server/ipmi/ip", ("server_id",)),
    (r"/order/status/[0-9]+", ()),
    (r"/order/label/[0-9]+", ()),
)

DAY_CHOICES = range(1, 11)
MONTH_CHOICES = (1,)
QUOTE_LIFETIME = timedelta(minutes=15)
MONTH_MIN = timedelta(days=30)
MONTH_MAX = timedelta(days=31)
CURRENCIES = ("USD", "CAD")
EXPIRY_GRACE = timedelta(hours=6)
BODY_KEYS = {"id", "os_id", "billing_term_id", "currency", "reference", "max_total"}
REFERENCE_RE = re.compile(r"gth-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
JWT_RE = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")
# Speed bumps only: a process can unset these. See SKILL.md.
AGENT_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "AI_AGENT", "CI")

EXIT_UNVERIFIED = 3
EXIT_NOT_IMPLEMENTED = 4


# ----- output safety -----

def redact(text):
    """Remove GTHost key values and anything shaped like a JWT."""
    for name, value in os.environ.items():
        if name.startswith("GTHOST_") and name.endswith("_KEY") and value:
            text = text.replace(value, "[redacted]")
    return JWT_RE.sub("[redacted]", text)


def clean(value):
    """Make API text safe to print: no control or escape characters."""
    return "".join(c if c.isprintable() else "?" for c in str(value))


# ----- auth + request -----

def _keys():
    public = os.environ.get("GTHOST_PUBLIC_KEY")
    private = os.environ.get("GTHOST_PRIVATE_KEY")
    if bool(public) != bool(private):
        sys.exit("Set both GTHOST_PUBLIC_KEY and GTHOST_PRIVATE_KEY, or neither.")
    return (public, private) if public else None


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign_token(method, path, query_string, body, public, private, now=None):
    """Mint a one-request HS256 JWT as described in the GTHost API docs.

    path includes /api. query_string and body must match the bytes sent.
    """
    now = int(time.time()) if now is None else now
    header = {"alg": "HS256", "typ": "JWT", "kid": public}
    claims = {
        "iat": now,
        "exp": now + 60,
        "m": method,
        "p": path,
        "qh": hashlib.sha256(query_string.encode()).hexdigest(),
        "bh": hashlib.sha256(body.encode()).hexdigest(),
        "jti": secrets.token_urlsafe(18),
    }
    signing = ".".join(
        _b64(json.dumps(part, separators=(",", ":")).encode())
        for part in (header, claims))
    sig = hmac.new(private.encode(), signing.encode(), hashlib.sha256).digest()
    return f"{signing}.{_b64(sig)}"


def api_get(path, query=None, auth="required"):
    """GET an allowlisted read-only path. There is no retry.

    auth: "required", "optional" (sign if keys are set) or "none".
    """
    query = query or {}
    allowed = next((keys for pattern, keys in READ_ONLY
                    if re.fullmatch(pattern, path)), None)
    if allowed is None or set(query) - set(allowed):
        sys.exit(f"refusing request outside the read-only allowlist: {path}")
    query_string = urllib.parse.urlencode(query, doseq=True)
    headers = {"Accept": "application/json", "User-Agent": "gthost-skill"}
    keys = None if auth == "none" else _keys()
    if auth == "required" and not keys:
        sys.exit("GTHOST_PUBLIC_KEY and GTHOST_PRIVATE_KEY must be set. "
                 "Create an API key in the panel at https://cp.gthost.com/ "
                 "and keep the balance at zero. See SKILL.md.")
    if keys:
        token = sign_token("GET", BASE_PATH + path, query_string, "", *keys)
        headers["Authorization"] = f"Bearer {token}"
    url = HOST + BASE_PATH + path
    if query_string:
        url += "?" + query_string
    try:
        # no redirects: the token must never reach another URL or host
        return http_json("GET", url, headers=headers, timeout=60,
                         follow_redirects=False)
    except HTTPError as e:
        hint = ""
        if 300 <= e.code < 400:
            hint = "\nredirect refused; nothing was followed"
        elif e.code in (401, 403):
            hint = "\ncheck the key pair, system clock and any IP restriction"
        elif e.code == 429:
            hint = "\nrate limited; wait before trying again"
        # redact before truncating so no partial key survives the cut
        detail = clean(redact(e.body)[:500])
        sys.exit(redact(f"gthost GET {path} failed: {e.code} {clean(e.reason)}\n"
                        f"{detail}{hint}"))
    except (OSError, ValueError, http.client.HTTPException) as e:
        sys.exit(redact(f"gthost GET {path} failed: {clean(e)}"))


# ----- money + offers -----

def money(value, label="amount"):
    """Parse a positive finite amount; exit on anything else."""
    try:
        if isinstance(value, bool):
            raise InvalidOperation
        amount = Decimal(str(value))
    except InvalidOperation:
        sys.exit(f"{label} is not a number: {clean(value)}")
    if not amount.is_finite() or amount <= 0:
        sys.exit(f"{label} must be a positive number, got {clean(value)}")
    return amount


def find_offer(item_id, unit, length, currency, vps=False):
    """Return the caller's live price for one stock item and term.

    unit is "days" or "months". Exits unless the API priced exactly that term.
    """
    query = {"currency": currency, "page_size": -1,
             "billing_term": "daily" if unit == "days" else "monthly",
             unit: length}
    if vps:
        query["vps"] = "true"
    resp = api_get("/forsale2", query)
    item = next((s for s in resp.get("servers", [])
                 if s.get("id") == item_id), None)
    if item is None:
        sys.exit(f"item {item_id} is not in stock for this search. "
                 "Check the id, --vps and the term.")
    pricing = item.get("pricing")
    if not isinstance(pricing, dict):
        sys.exit("API returned no account pricing for this item.")
    term = pricing.get("billing_term") or {}
    other = "months" if unit == "days" else "days"
    if (term.get(unit) != length or term.get(other) not in (0, None)
            or not isinstance(term.get("id"), int)):
        sys.exit(f"API priced a different term than {length} {unit}: {clean(term)}")
    if pricing.get("currency") != currency:
        sys.exit(f"API priced in {clean(pricing.get('currency'))}, not {currency}.")
    raw = pricing.get("total")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        # max_total is sent as this value, so it must be a JSON number
        sys.exit(f"pricing.total is not a number: {clean(raw)}")
    return {
        "item": item,
        "term_id": term["id"],
        "total": money(pricing.get("total"), "pricing.total"),
        "raw_total": pricing["total"],
        "balance": (resp.get("account") or {}).get("balance"),
    }


def list_servers():
    servers = api_get("/server")
    if not isinstance(servers, list):
        sys.exit("unexpected response from GET /server; expected a list")
    return servers


# ----- quote files -----

def quote_dir():
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "cloudlib" / "gthost-quotes"


def save_quote(quote):
    folder = quote_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)
    path = folder / f"{quote['request']['reference']}.json"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(quote, f, indent=2)
    return path


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _quote_types_ok(body, term, quote):
    """The body is sent as is, so every field must have its documented type."""
    number = body["max_total"]
    return (all(_is_int(body[k]) for k in ("id", "os_id", "billing_term_id"))
            and _is_int(term["length"]) and body["currency"] in CURRENCIES
            and isinstance(number, (int, float)) and not isinstance(number, bool)
            and isinstance(quote.get("vps"), bool)
            and not (quote["vps"] and term["unit"] == "days"))


def load_quote(reference):
    if not REFERENCE_RE.fullmatch(reference):
        sys.exit(f"not a quote reference: {clean(reference)}")
    path = quote_dir() / f"{reference}.json"
    if not path.exists():
        sys.exit(f"no saved quote {reference} in {path.parent}")
    try:
        quote = json.loads(path.read_text())
        body, term = quote["request"], quote["term"]
        lengths = {"days": DAY_CHOICES, "months": MONTH_CHOICES}[term["unit"]]
        valid = (set(body) == BODY_KEYS and body["reference"] == reference
                 and term["length"] in lengths
                 and _quote_types_ok(body, term, quote))
        valid = (valid and datetime.fromisoformat(
            quote["expires_at"]).tzinfo is not None)
    except (ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        sys.exit(f"quote file {path} is damaged or was edited; make a new quote")
    return quote


# ----- human gate -----

def human_terminal_problem():
    """Why this process does not look like a person at a terminal, or None."""
    found = [name for name in AGENT_ENV if os.environ.get(name)]
    if found:
        return f"agent or CI environment detected ({', '.join(found)})"
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return "stdin and stdout must be an interactive terminal"
    return None


def vps_opt_in(args):
    """GTHost VPS ordering is off unless a person opts in at a terminal."""
    if not args.allow_vps:
        sys.exit("GTHost VPS ordering is off; use the digitalocean skill for "
                 "a VPS. A person can pass --allow-vps in their own terminal.")
    problem = human_terminal_problem()
    if problem:
        sys.exit(f"--allow-vps needs a person: {problem}")


def typed_confirmation(phrase):
    print(f"Type this exactly to confirm: {phrase}")
    return input("> ").strip() == phrase


# ----- read-only commands -----

def cmd_test(args):
    print(json.dumps(api_get("/test"), indent=2))


def cmd_regions(args):
    resp = api_get("/forsale2", {"page_size": 1}, auth="none")
    region = (resp.get("filters") or {}).get("region") or {}
    for r in region.get("list", []):
        print(f"{r.get('key')}\t{clean(r.get('param'))}")


def cmd_catalog(args):
    if args.days and args.vps:
        sys.exit("VPS have no daily term; drop --days.")
    query = {"currency": args.currency, "page_size": args.limit,
             "sort": "price", "order": "asc"}
    if args.days:
        query.update(billing_term="daily", days=args.days)
    if args.vps:
        query["vps"] = "true"
        print("note: GTHost VPS ordering is off by default; DigitalOcean is "
              "the VPS choice", file=sys.stderr)
    if args.region:
        query["region"] = args.region
    resp = api_get("/forsale2", query, auth="none" if args.public else "optional")
    if args.json:
        print(json.dumps(resp, indent=2))
        return
    per = "day" if args.days else "mo"
    for s in resp.get("servers", []):
        parts = [s.get("id"), (s.get("region") or {}).get("name", "-"),
                 f"list {s.get('price')} {args.currency}/{per}"]
        pricing = s.get("pricing")
        if pricing:
            parts.append(f"total {pricing.get('total')} {pricing.get('currency')}")
        parts.append(s.get("name"))
        for field in ("cpu", "ram", "hdd"):
            parts.append(" + ".join(x.get("name", "?") for x in s.get(field) or []))
        parts.append((s.get("port_speed") or {}).get("name", "-"))
        print("\t".join(clean(p) for p in parts))
    print(f"# {len(resp.get('servers', []))} of {resp.get('total', '?')} items",
          file=sys.stderr)


def cmd_os_options(args):
    resp = api_get("/server/os-options", {"id": args.item_id})
    for o in resp.get("items", []):
        note = "\t(no OS)" if o.get("without_os") else ""
        print(f"{o.get('id')}\t{clean(o.get('name'))}{note}")


def cmd_list(args):
    servers = list_servers()
    if args.json:
        print(json.dumps(servers, indent=2))
        return
    for s in servers:
        print("\t".join(clean(s.get(k) or "-") for k in
                        ("server_id", "order_id", "custom_name", "server_name",
                         "server_ip", "os_name")))


def cmd_show(args):
    print(json.dumps(api_get("/server", {"server_id": args.server_id}), indent=2))


def cmd_order_status(args):
    print(json.dumps(api_get(f"/order/status/{args.order_id}"), indent=2))


def cmd_order_label(args):
    print(json.dumps(api_get(f"/order/label/{args.order_id}"), indent=2))


def cmd_ipmac(args):
    resp = api_get("/server/ipmac-binding", {"server_id": args.server_id})
    print(json.dumps(resp, indent=2))


def cmd_ipmi_ip(args):
    resp = api_get("/server/ipmi/ip", {"server_id": args.server_id})
    print(json.dumps(resp, indent=2))


# ----- ordering (dry run only) -----

def cmd_quote(args):
    unit, length = ("days", args.days) if args.days else ("months", args.months)
    if args.vps:
        vps_opt_in(args)
    if args.vps and unit == "days":
        sys.exit("VPS have no daily term; use --months 1.")
    ceiling = money(args.max_total, "--max-total")
    offer = find_offer(args.id, unit, length, args.currency, args.vps)
    if offer["total"] > ceiling:
        sys.exit(f"total {offer['total']} {args.currency} is above the ceiling "
                 f"{ceiling}; no quote saved")
    if args.vps:
        print("note: --os-id is not validated for VPS (endpoint not in the spec)",
              file=sys.stderr)
    else:
        options = api_get("/server/os-options", {"id": args.id}).get("items", [])
        if args.os_id not in [o.get("id") for o in options]:
            sys.exit(f"os_id {args.os_id} is not offered for item {args.id}; "
                     "see os-options")
    servers = list_servers()
    now = datetime.now(timezone.utc)
    reference = f"gth-{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    item = offer["item"]
    quote = {
        "created_at": now.isoformat(),
        "expires_at": (now + QUOTE_LIFETIME).isoformat(),
        "request": {
            "id": args.id,
            "os_id": args.os_id,
            "billing_term_id": offer["term_id"],
            "currency": args.currency,
            "reference": reference,
            "max_total": offer["raw_total"],
        },
        "term": {"unit": unit, "length": length},
        "vps": args.vps,
        "name": clean(item.get("name")),
        "ceiling": str(ceiling),
        "balance_before": offer["balance"],
        "order_ids_before": sorted(str(s.get("order_id")) for s in servers),
    }
    path = save_quote(quote)
    region = (item.get("region") or {}).get("name", "-")
    print(f"quote    {reference}")
    print(f"item     {args.id} {quote['name']} ({clean(region)})")
    print(f"term     {length} {unit}, billing_term_id {offer['term_id']}")
    print(f"total    {offer['total']} {args.currency} (ceiling {ceiling})")
    print(f"balance  {clean(offer['balance'])} {args.currency}")
    print(f"expires  {quote['expires_at']}")
    print(f"saved    {path}")
    if isinstance(offer["balance"], (int, float)) and offer["balance"] < offer["total"]:
        print("warning: balance is below the total; a purchase would get a 402")
    print("renewal: the API cannot read or set auto-renew; check it in the panel")
    print(f"next: gthost_server.py buy --quote {reference}  (dry run)")


def cmd_buy(args):
    quote = load_quote(args.quote)
    body, term = quote["request"], quote["term"]
    total = money(body["max_total"], "quoted total")
    ceiling = None
    if args.max_total is not None:
        ceiling = money(args.max_total, "--max-total")
        if total > ceiling:
            sys.exit(f"quoted total {total} is above the ceiling {ceiling}")
    expired = datetime.now(timezone.utc) >= datetime.fromisoformat(quote["expires_at"])
    if not args.execute:
        print(json.dumps({"dry_run": True, "method": "POST",
                          "url": f"{HOST}{BASE_PATH}/order/buy", "body": body},
                         indent=2))
        if expired:
            print("this quote has expired; make a new one before ordering")
        print("dry run: nothing was sent")
        return
    if ceiling is None:
        sys.exit("--execute requires --max-total typed on this command")
    if quote["vps"]:
        vps_opt_in(args)
    problem = human_terminal_problem()
    if problem:
        sys.exit(f"refusing to order: {problem}. A person must run this "
                 "in their own terminal.")
    if expired:
        sys.exit("quote expired; make a new quote")
    offer = find_offer(body["id"], term["unit"], term["length"],
                       body["currency"], bool(quote.get("vps")))
    if offer["term_id"] != body["billing_term_id"] or offer["total"] != total:
        sys.exit(f"price or term changed since the quote (now {offer['total']} "
                 f"{body['currency']}); make a new quote")
    print(f"item     {body['id']} {clean(offer['item'].get('name'))}")
    print(f"term     {term['length']} {term['unit']}")
    print(f"os_id    {clean(body['os_id'])}")
    print(f"charge   {total} {body['currency']} from the account balance, "
          "non-refundable")
    print("renewal  not controllable through the API; check the panel afterwards")
    phrase = (f"BUY {term['length']} {term['unit']} {total} {body['currency']} "
              f"{secrets.token_hex(2)}")
    if not typed_confirmation(phrase):
        sys.exit("aborted: confirmation did not match")
    print("Live ordering is not implemented in this version. Nothing was sent.",
          file=sys.stderr)
    sys.exit(EXIT_NOT_IMPLEMENTED)


def cmd_reconcile(args):
    """Look for evidence that an order went through. Never re-sends it."""
    quote = load_quote(args.quote)
    body = quote["request"]
    before = set(quote.get("order_ids_before", []))
    new = [s for s in list_servers() if str(s.get("order_id")) not in before]
    resp = api_get("/forsale2", {"currency": body["currency"], "page_size": 1})
    balance = (resp.get("account") or {}).get("balance")
    print(f"balance at quote: {clean(quote.get('balance_before'))}, "
          f"now: {clean(balance)} {body['currency']}")
    matched = False
    for s in new:
        same = str(s.get("server_id")) == str(body["id"])
        matched = matched or same
        note = "matches the quoted item" if same else "different item"
        print(f"new order {clean(s.get('order_id'))}, server "
              f"{clean(s.get('server_id'))}: {note}")
    if matched:
        print("The order appears to have gone through. Do not send it again.")
        return
    print("Inconclusive. This does not show the order failed. Do not re-send it; "
          "check orders and balance history in the panel.")
    sys.exit(EXIT_UNVERIFIED)


def cmd_verify_order(args):
    """Check the expiry against the bought term, then get a renewal check."""
    try:
        paid_at = parse_ttl(args.paid_at)
    except ValueError:
        sys.exit("--paid-at must be ISO8601, e.g. 2026-11-28T18:00:00Z")
    if paid_at > datetime.now(timezone.utc) + timedelta(minutes=5):
        sys.exit("--paid-at is in the future")
    term = timedelta(days=args.days) if args.days else MONTH_MAX
    low = timedelta(days=args.days) if args.days else MONTH_MIN
    status = api_get(f"/order/status/{args.order_id}")
    expires = status.get("date_expired")
    print(f"status: {clean(status.get('status'))}, expires: {clean(expires)}")
    if not expires:
        print("UNVERIFIED: no expiry date yet; run this again later")
        sys.exit(EXIT_UNVERIFIED)
    try:
        expires_at = parse_ttl(str(expires))
    except ValueError:
        sys.exit(f"cannot read date_expired: {clean(expires)}")
    if expires_at > paid_at + term + EXPIRY_GRACE:
        sys.exit("ALERT: expiry is later than the bought term allows. The order "
                 "may have renewed or used a longer term. Check the panel now.")
    if expires_at < paid_at + low - EXPIRY_GRACE:
        # e.g. a daily term where a month was meant; data goes at expiry
        sys.exit("ALERT: expiry is earlier than the bought term. The order may "
                 "have used a shorter term. Check the panel now.")
    manifest.remove(PROVIDER, args.order_id)
    manifest.add(PROVIDER, args.order_id, f"gthost-order-{args.order_id}",
                 expires_at)
    print("expiry fits the term and is recorded in the local manifest")
    print("The API cannot show auto-renew. In the panel, confirm it is off.")
    problem = human_terminal_problem()
    if problem:
        print(f"UNVERIFIED auto-renew: {problem}")
        sys.exit(EXIT_UNVERIFIED)
    if not typed_confirmation(f"RENEW OFF {args.order_id}"):
        print("UNVERIFIED auto-renew: not confirmed")
        sys.exit(EXIT_UNVERIFIED)
    print("auto-renew confirmed off by you")


def cmd_manifest(args):
    entries = manifest.list_entries(provider=PROVIDER)
    if not entries:
        print("(empty)")
        return
    now = datetime.now(timezone.utc)
    for e in entries:
        expired = "EXPIRED" if datetime.fromisoformat(e["ttl"]) <= now else ""
        print(f"{e['instance_id']}\t{e['name']}\t{e['ttl']}\t{expired}")


# ----- argparse -----

def _add_term(parser, required):
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--days", type=int, choices=DAY_CHOICES, metavar="1-10",
                       help="daily term, stock dedicated servers only")
    if required:
        group.add_argument("--months", type=int, choices=MONTH_CHOICES,
                           help="1 is a 30 day term; longer terms are refused")


def build_parser():
    p = argparse.ArgumentParser(
        prog="gthost_server.py",
        description="GTHost read-only queries and dry-run ordering")
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name, func, help_text):
        c = sub.add_parser(name, help=help_text)
        c.set_defaults(func=func)
        return c

    command("test", cmd_test, "Check API authentication")
    command("regions", cmd_regions, "List region ids (no auth)")

    c = command("catalog", cmd_catalog, "Servers in stock, cheapest first")
    _add_term(c, required=False)
    c.add_argument("--vps", action="store_true")
    c.add_argument("--region", type=int, action="append", help="repeatable")
    c.add_argument("--currency", choices=CURRENCIES, default="USD")
    c.add_argument("--limit", type=int, default=20)
    c.add_argument("--public", action="store_true",
                   help="do not sign the request even if keys are set")
    c.add_argument("--json", action="store_true")

    c = command("os-options", cmd_os_options, "OS choices for a stock server")
    c.add_argument("item_id", type=int)

    c = command("list", cmd_list, "List your servers")
    c.add_argument("--json", action="store_true")

    for name, func, arg, help_text in (
            ("show", cmd_show, "server_id", "Show a server"),
            ("order-status", cmd_order_status, "order_id", "Provisioning status"),
            ("order-label", cmd_order_label, "order_id", "Read an order label"),
            ("ipmac", cmd_ipmac, "server_id", "Read IP-MAC bindings"),
            ("ipmi-ip", cmd_ipmi_ip, "server_id", "Read IPMI public IP status")):
        command(name, func, help_text).add_argument(arg, type=int)

    c = command("quote", cmd_quote, "Price one item and save a 15 minute quote")
    c.add_argument("--id", type=int, required=True, help="item id from catalog")
    c.add_argument("--os-id", type=int, required=True)
    _add_term(c, required=True)
    c.add_argument("--max-total", required=True, help="price ceiling")
    c.add_argument("--currency", choices=CURRENCIES, default="USD")
    c.add_argument("--vps", action="store_true",
                   help="off by default; use DigitalOcean for a VPS")
    c.add_argument("--allow-vps", action="store_true",
                   help="person only: opt in to a GTHost VPS quote")

    c = command("buy", cmd_buy, "Show the order request (dry run by default)")
    c.add_argument("--quote", required=True, help="reference from quote")
    c.add_argument("--max-total", help="price ceiling; required with --execute")
    c.add_argument("--allow-vps", action="store_true",
                   help="person only: needed to execute a VPS quote")
    c.add_argument("--execute", action="store_true",
                   help="human only: run the approval gate (ordering is disabled)")

    c = command("reconcile", cmd_reconcile,
                "After a timeout, check whether an order went through")
    c.add_argument("--quote", required=True)

    c = command("verify-order", cmd_verify_order,
                "Check expiry and auto-renew after an order")
    c.add_argument("order_id", type=int)
    c.add_argument("--paid-at", required=True, help="ISO8601 payment time")
    group = c.add_mutually_exclusive_group(required=True)
    group.add_argument("--days", type=int, choices=DAY_CHOICES, metavar="1-10")
    group.add_argument("--months", type=int, choices=MONTH_CHOICES)

    command("manifest", cmd_manifest, "Show recorded order expiries")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (KeyboardInterrupt, EOFError):
        sys.exit("aborted")


if __name__ == "__main__":
    main()
