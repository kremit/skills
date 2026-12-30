# GTHost skill design

Date: 2026-11-28

Skill: `cloud/gthost/`

Status: read-only commands and dry-run ordering are built. Live ordering is not.

Decisions (owner, 2026-11-28): quote only for now. Real daily or monthly **dedicated** purchases may come later, so the design stays ready for them. No GTHost VPS will be booked: DigitalOcean covers VPS and is cheaper, so GTHost VPS quotes are refused unless a person opts in with `--allow-vps` at a real terminal. The panel offers no per-key permission setting (section 11).

## 1. Goal

Provision temporary GTHost dedicated servers, mainly a 1 day or a 30 day purchase, without letting an agent spend money. VPS needs go to the DigitalOcean skill.

## 2. Sources and confidence

| Source | Used for |
|---|---|
| OpenAPI 3.0 spec embedded in <https://cp.gthost.com/api/docs/swagger-ui-init.js> (13 paths, 16 operations) | Endpoints, auth, order contract |
| <https://cp.gthost.com/nstatic/web/components/swagger.js> | Reference JWT signer |
| Unsigned `GET /api/forsale2` | Live catalog and list prices |
| <https://cp.gthost.com/en/page/terms> (same text as <https://gthost.com/terms>) | Billing, deletion, refunds |
| <https://gthost.com/instant-servers>, <https://gthost.com/promotions> | Daily rental marketing |
| <https://hostscout.ca/review/gthost> (third party) | Terms date of April 12, 2026; the extracted terms text showed none |

No third-party API client turned up in web or GitHub searches. The many GTHost repos on GitHub that surfaced look like affiliate pages and were not relied on.

Labels used below:

- **documented**: defined in the OpenAPI spec or the terms
- **observed**: seen in an unsigned request
- **inferred**: referenced or implied, not defined

Signed reads tested by the owner on 2026-11-28: `test` returned `result: true`, and 1, 2 and 10 day plus 1 month catalog pricing matched the documented shape. Other signed responses are documented only.

| Area | Confidence | Why |
|---|---|---|
| Catalog and list prices | High | Observed |
| JWT signing | High | Accepted by the server |
| Account pricing and billing term ids | High for tested terms | 1 month is id 1; 1, 2 and 10 days are ids 6, 12 and 21 |
| Order request and statuses | Medium | Documented; never called |
| Idempotency by `reference` | Medium | One documented claim; edge cases unstated |
| Billing and deletion rules | Medium-high | Published terms |
| Cancellation steps | Low-medium | Terms only; no API |
| Auto-renew | Low-medium | Not in the API; seen in the panel (section 11) |
| Server login credentials | Unknown | Not in the API |
| VPS management API | Low | Inferred |

## 3. Auth model

Base URL: `https://cp.gthost.com/api`. Each account API key is a public and private key pair.

### JWT (documented, preferred, used by the skill)

`Authorization: Bearer <token>`, a new token for each request.

- Header: `alg` HS256, `typ` JWT, `kid` the public key
- Claims: `iat`, `exp` (at most 60 seconds later), `m` method, `p` full path including `/api`, `qh` SHA-256 hex of the raw query string, `bh` SHA-256 hex of the raw body, `jti` random 16 to 64 characters
- Signature: HMAC-SHA256 with the private key
- `jti` is required and single use on replay-protected endpoints (`POST /order/buy`, `PUT /order/label/{id}`)

### Legacy MD5 (documented, not used)

A `key` query parameter holds `md5(query + '&' + private) + '_' + public`. It is replayable, ends up in URL logs, and is rejected on replay-protected endpoints.

### Permissions

- An **order grant** on the key controls purchases; without it `POST /order/buy` returns 403 (documented).
- 403 also covers disabled payments, an API order limit, a VPS limit, a daily-server limit and a daily purchase limit. Values are unknown.
- Endpoints tagged **Secure** work only from trusted networks.
- Sub-user keys exist and price for the master account. Their permissions are unknown.
- `GET /forsale2` accepts unsigned requests and then returns list prices only.
- Unsigned `/server/os-options` and `/vps/os-options` returned 403 with a plain `Forbidden` body (observed).

### Token handling in the skill

- `GTHOST_PUBLIC_KEY` and `GTHOST_PRIVATE_KEY` come from the environment only. No flag, no config file.
- Keys are not stored in quote files or printed. Error text is scrubbed of key values and JWTs.
- The agent environment holds a key only when it cannot buy: a sub-user key without purchase permission (unverified) or a zero balance.

## 4. Endpoint inventory

Classes: **read**, **read (secret)**, **change** (alters state, no direct charge), **destructive** (can cut service or access), **money**.

| Method and path | Params | Class | Source | Skill |
|---|---|---|---|---|
| `GET /test` | none | read | documented | `test` |
| `GET /forsale2` | see below | read | documented, observed | `regions`, `catalog`, `quote` |
| `GET /server/os-options` | `id`* | read | documented | `os-options` |
| `GET /server` | `server_id` | read | documented | `list`, `show` |
| `GET /server/ipmac-binding` | `server_id`* | read | documented | `ipmac` |
| `POST /server/ipmac-binding` | `server_id`*; body `status`, `bindings[]` of `ip`, `mac` | destructive | documented | none |
| `GET /server/ipmi/ip` | `server_id`* | read | documented | `ipmi-ip` |
| `GET /server/ipmi/ip?request_new=1` | `server_id`*, `request_new` | change, despite GET | documented | refused |
| `GET /server/ipmi/credentials` (Secure) | `server_id`* | read (secret) | documented | refused |
| `PUT /server/ipmi/credentials` (Secure) | `server_id`* | destructive | documented | none |
| `POST /server/name` | `server_id`*, `custom_name`* (query) | change | documented | none |
| `GET /server/power` | `server_id`*, `server_action`* of `on`, `off`, `restart` | **destructive, despite GET** | documented | refused |
| `GET /server/bandwidth/chart` | `server_id`*, `period`, `width`, `height` | read (PNG) | documented | none |
| `GET /order/status/{id}` | path `id`* | read | documented | `order-status`, `verify-order` |
| `GET /order/label/{id}` | path `id`* | read | documented | `order-label` |
| `PUT /order/label/{id}` | path `id`*; body `label`* up to 64 characters | change | documented | none |
| `POST /order/buy` | body, see section 5 | **money** | documented | dry run |
| `GET /vps`, `GET /vps?order_id=` | paging, `order_id` | read | inferred | none |
| `GET /vps/{id}` | path `id` | read | inferred | none |
| `GET /vps/os-options` | unknown | read | inferred | none |
| VPS start, stop, reboot | `action`; method and path unknown | destructive | inferred from the `VpsStateRequest` schema | none |

`*` marks a required parameter.

There is **no documented endpoint** for cancel, renew, auto-renew, balance top-up, reinstall, SSH keys, user data or looking up an order by `reference`.

Because two GETs change state, "GET only" is not a safety rule. The skill allows an explicit list of paths and query keys and refuses everything else.

### `GET /forsale2` parameters

- Mode: `vps`, `storage`, `auction`, `backupstorage`
- Term: `billing_term` (`monthly`, `daily`), `months` (1, 3, 6, 12; signed), `days` (1 to 10; signed)
- Filters: `region`, `cpu_vendor`, `cpu`, `gpu`, `ram`, `core_count`, `cpu_count`, `hdd_type`, `hdd_capacity`, `hdd_count`, `link_speed`, `traffic`, `storage_quota`, `price`. Range filters take two values. The spec names them without `[]` and does not say how arrays are encoded; the skill sends repeated keys (`region=3&region=4`), which is unverified for more than one region
- Output: `currency` (`USD`, `CAD`), `sort`, `order`, `page`, `page_size` (-1 for all)

There is no item id filter, so `quote` downloads the matching catalog (about 3 MB unsigned for all dedicated stock).

Signed requests add `account` (`user_id`, `currency`, `balance`, `discount_fixed`, `billing_term`, `tax`) and per item `pricing` (`price`, `subtotal`, `discounts`, `tax`, `total`, `billing_term{id, months, days}`). `total` is documented as the amount charged. World mode returns no pricing.

### Item ids

- Positive: stock server or legacy VPS (`servers.id`)
- Negative: cloud VPS plan, or backup storage encoded as `-(service id * 1000 + region id)`
- The number in `order_link` is a different id (observed: item 531, link 323226)

### Catalog snapshot (observed, unsigned)

| Set | Items | List price, USD |
|---|---|---|
| Dedicated, monthly | 2677 in 22 regions | 44 to 1199 per month |
| Dedicated, daily | 2635 | 5 to 52 per day |
| VPS, monthly only | 209 in 19 regions | 4 to 50 per month |

For 2037 of 2635 daily-eligible servers, 10 daily payments cost more than one month. The median break-even is 9 days. Unsigned daily prices may exclude the "daily commission" named in the pricing schema, which would move break-even earlier. Stock changes constantly.

## 5. Order flow

### Request (documented)

```json
{
  "id": 531,
  "os_id": 94,
  "billing_term_id": 0,
  "currency": "USD",
  "reference": "gth-20261128T180000Z-1a2b3c4d",
  "max_total": 6.0
}
```

- Required: `id`, `billing_term_id`, `reference`
- `os_id`: required for servers and VPS, rejected for backup storage
- `billing_term_id`: take it from `pricing.billing_term.id`; the `0` above is a placeholder. Observed: 1 month is id 1, and 1, 2 and 10 days are ids 6, 12 and 21. Each tested length has its own id, so the schema wording and its example `1` should not be read as a day count. Never derive or hard-code an id. `max_total` set to the exact quoted total and the expiry check in `verify-order` stay as guards
- `reference`: `[A-Za-z0-9_.:-]`, up to 64 characters
- `max_total`: the server refuses if its total is higher
- Payment comes from the account balance, in full, at once

### Responses (documented)

| Code | Meaning |
|---|---|
| 201 | Created, paid, provisioning |
| 200 | This `reference` already exists; `charged` is null |
| 400 | Invalid parameter |
| 402 | Insufficient balance |
| 403 | No order grant, payments disabled, or a limit reached |
| 404 | Item or OS not found |
| 409 | Sold or reserved, total above `max_total`, or no IPs |
| 429 | Too many purchase requests |
| 503 | Failed after creation, rolled back, nothing charged |

Success returns `order_id`, `server_id` (null for cloud VPS until provisioned), `provider`, `status`, `charged`, `currency`, `reference`.

### 1 day server

Stock dedicated only.

1. Person: fund the balance for this purchase.
2. `catalog --days 1`, pick an item.
3. `os-options ITEM`, pick an OS.
4. `quote --id ITEM --os-id OS --days 1 --max-total N`. This reads `GET /forsale2?billing_term=daily&days=1`, checks that exactly that term was priced, and snapshots `GET /server` and the balance.
5. `buy --quote REF` prints the request.
6. Purchase: today the person orders in the panel. Later, `buy --execute` in the person's terminal.
7. Poll `order-status ID` until `active`. `failed` means provisioning is overdue; contact support.
8. `list` or `show` for the IP. Get login details (channel unknown).
9. `verify-order ID --days 1 --paid-at TIME`, and confirm in the panel that auto-renew is off.
10. Copy data off before the 24 hours end.

### 30 day server

Same flow with `--months 1` (`billing_term=monthly&months=1`) and `verify-order ID --months 1`. A GTHost VPS (`--vps --allow-vps`, person only, OS id unvalidated) is off by default; use DigitalOcean. Then, in the panel, schedule cancellation for the end of the period as soon as the server is confirmed good.

Daily terms run from 1 to 10 days. A 30 day purchase is the 1 month term. The terms define a month as 30 days from payment. The skill refuses 3, 6 and 12 months.

## 6. Money safety

### Built now

| Control | Where |
|---|---|
| No code sends `POST /order/buy` | `api_get` is the only network path |
| Path and query allowlist, so `/server/power` and `request_new` cannot be sent | `READ_ONLY` |
| Redirects are refused, so a signed token never reaches another URL or host | `api_get`, `http_json(follow_redirects=False)` |
| Quote fields must have their documented types; `max_total` must be a JSON number | `load_quote`, `find_offer` |
| GTHost VPS quotes and VPS executes need `--allow-vps` from a person at a terminal | `vps_opt_in` |
| `buy` is a dry run unless `--execute` | `cmd_buy` |
| Ceiling on `quote`, typed again on `buy --execute`; request `max_total` is the quoted total | `cmd_quote`, `cmd_buy` |
| Amounts must be finite and positive | `money` |
| Priced term and currency must match the request | `find_offer` |
| Quotes expire after 15 minutes; edited terms or body keys are refused | `load_quote` |
| Item is re-priced before approval; any change aborts | `cmd_buy` |
| Every execute, daily or monthly, needs a person: agent and CI check, terminal check, typed phrase with a one-time code | `human_terminal_problem`, `typed_confirmation` |
| No retry anywhere | `api_get` |
| No renewal field is ever sent; expiry is checked against the term in both directions after the order, and renewal needs the person's confirmation | `cmd_verify_order` |

Daily purchases get the same gate as 30 day ones: if a daily server renews, charges repeat without a new order.

### What the gate cannot do

A process running as the same user can unset environment variables, allocate a pseudo-terminal, read the one-time code and type it. The terminal gate prevents accidents. The boundaries that hold against a determined agent are outside the script:

1. **The agent never has an order-granted key.** GTHost enforces this with 403.
2. **The balance is the spending cap.** Keep it near zero and top up per purchase. Confirm there is no auto top-up or card auto-charge.
3. Optional: a Claude Code deny rule for commands containing `gthost_server.py buy` with `--execute`. Also a speed bump.

Verify item 1 once: check the agent key's grants in the panel.

### Required before enabling live orders

- Auto-renew behavior confirmed (section 8). If renewal defaults on and cannot be turned off before charging, keep ordering in the panel.
- Term ids checked for 1, 2 and 10 days and 1 month (no collision). If a quoted id for any other length equals a monthly id, refuse that order.
- Mark a quote as used before sending and refuse a second execute of it; reuse the same `reference` only in the manual last-resort replay below.
- Refuse VPS quotes in the live path, or keep the `--allow-vps` gate.
- Read `GTHOST_ORDER_PUBLIC_KEY` and `GTHOST_ORDER_PRIVATE_KEY` only inside `buy --execute`. The person sets them in that terminal and unsets them afterwards.
- Write a local record with state `sending` before the request.
- Send one POST with a long timeout and **no redirects**: `http_json(..., follow_redirects=False)`. The default urllib handling can turn a POST into a GET and forwards the `Authorization` header, even to another host.
- Treat a timeout, dropped connection, unreadable reply or unlisted status as `unknown`. Block further orders until the person resolves it.
- Run `reconcile` after any unknown result and `verify-order` after success.

### After a timeout

The order may have gone through. Never resend automatically.

1. `reconcile --quote REF`: looks for a new `order_id` in `GET /server`, with `server_id` equal to the quoted item, and compares the balance. Stock servers have their `server_id` from the start (documented); that it equals the catalog item id is inferred. Cloud VPS may not appear.
2. Panel: orders, invoices and balance history.
3. If an order id is known, `order-status ID`.
4. Support ticket quoting the reference.
5. Last resort, by a person only: send the **identical** body with the **same** `reference`. The spec says this returns the existing order and never charges twice. If the first request never arrived, this **is** the purchase. Unstated: how long references are remembered, what a changed body does, and whether the replay check runs before the availability check.

An unchanged server list or balance proves nothing by itself.

## 7. Billing, renewal and cancellation traps

Terms section numbers in parentheses.

- Prepaid and **non-refundable** (4, 25.1). Credit has no cash value (25.4).
- Daily: 24 hour periods from payment. "Subsequent payments are due on each daily renewal" (4).
- Daily: warnings 12 hours and 1 hour before the end. Renew or convert to monthly, or **all data is deleted immediately** at expiry (12, 24).
- Monthly: 30 days from payment. Unpaid means suspension, usually within 24 hours of the due date, and termination 3 days after it (24), with deletion within 3 days of termination (12).
- Cancellation through the panel or support, effective at the end of the period (12).
- Early cancel of a monthly dedicated server: recalculation at the daily rate only on request and at GTHost's discretion, paid as credit (25.3).
- The terms say a daily server "must" be renewed, which suggests it lapses by default. Whether the panel can renew from the balance automatically is **unknown**. A search summary of user reviews mentions auto-renewal, but the page could not be read to check it.
- The API exposes `date_expired` and a `cancel_wait` state, but no way to cancel or to read a renewal setting.
- Blocked by default on daily dedicated and VPS: 25 and 465 TCP/UDP, 587, 389 and 3389 TCP, 111 UDP, 137 to 139 and 445 TCP/UDP (2). Opening them is discretionary.
- No SLA credits for daily services (28).
- Taxes apply. Signed pricing shows Canadian tax by the buyer's province.
- Price changes get 30 days notice (4).
- Fraud screening can delay or reject orders (3). Photo ID may be requested (26). A chargeback found valid costs CAD 100 (25.2).

## 8. Gaps that need a logged-in browser session

### Keeping the session on your machine

- Log in yourself, in your own headed browser with a separate profile:

```bash
google-chrome --user-data-dir="$HOME/.local/share/gthost-capture" https://cp.gthost.com/
```

- No agent drives or attaches to this browser. Do not use `web-fetch --clone-profile` or a browser extension agent on it, and do not add a remote debugging port.
- Record with DevTools, Network tab, "Preserve log". Export the HAR with sensitive data excluded.
- A HAR can still hold passwords, keys, tokens and personal data in bodies. Never share it. Reduce it locally to methods, paths and key names with the filter below, review the output, then delete the HAR and, when finished, the profile.

```bash
jq '
  def shape:
    if type == "object" then with_entries(.value |= shape)
    elif type == "array" then (if length > 0 then [.[0] | shape] else [] end)
    else type end;
  def mask: gsub("[A-Za-z0-9_.-]{24,}"; "TOKEN") | gsub("[0-9]{2,}"; "N");
  [ .log.entries[]
    | select(.request.url | startswith("https://cp.gthost.com/"))
    | { method: .request.method,
        path: (.request.url | split("?")[0] | ltrimstr("https://cp.gthost.com") | mask),
        query_keys: [.request.queryString[]?.name],
        body: ((.request.postData.text // "" | try (fromjson | shape) catch null)
               // [.request.postData.params[]?.name]),
        status: .response.status,
        response: (.response.content.text // "" | try (fromjson | shape) catch null) }
  ] | unique
' gthost.har > gthost-shapes.json
```

Object keys are kept, so check that none is itself private.

### Do not click

Pay, buy, confirm order, cancel, renew, reboot, power, reinstall, reset, or delete. Screenshot those dialogs and close them. The one exception: turning auto-renew **off** on a service you already own, if you want it off anyway.

### Checklist

Menu names and URLs are unknown except where shown.

| # | Page | Capture |
|---|---|---|
| 1 | API keys | How keys are made; order grant per key; a read-only option; IP allowlist or trusted networks; sub-users; API order, daily-server and daily purchase limits |
| 2 | Balance and billing | Top-up methods and minimum; auto top-up; saved cards; whether renewals can charge a card; balance history; invoices |
| 3 | `/en/server/express/prepare/{id}?currency=usd&billing_term=daily` (from a catalog `order_link`) | Page requests; auto-renew control and default; balance or card; SSH key or password fields; OS list; total with tax and commission; term ids; whether loading reserves the item. Stop before payment |
| 4 | Same page with `billing_term=monthly` | Same items, plus any "cancel at end of period" option |
| 5 | A service you already own, if any. Do not buy one for this | Renewal toggle and default; cancel dialog and timing; daily renew and convert-to-monthly; expiry time zone; where root and IPMI logins appear |
| 6 | Orders list and detail | Status names; whether an API `reference` is shown; how a failed or pending order looks |
| 7 | Notifications | Expiry and renewal emails |
| 8 | SSH keys or profile, if present | Whether keys can be preloaded |

Then, in a normal terminal with the **non-order** key, run these read-only commands and share trimmed output:

```bash
./gthost_server.py test
./gthost_server.py catalog --days 1 --limit 2 --json | jq 'del(.account.user_id, .account.balance, .filters)'
./gthost_server.py catalog --days 3 --limit 2 --json | jq '.servers[].pricing'
./gthost_server.py os-options ITEM_ID
./gthost_server.py list    # remove IPs before sharing
```

These settle the signing, the daily term ids, the commission and the `GET /server` shape.

### Questions for GTHost support

- Is auto-renew on by default for API orders, daily and monthly? Can the API read or disable it?
- How can an API order be cancelled?
- How long is `reference` remembered? What happens on a replay with a different body?
- How are root credentials delivered for API orders?
- Are the VPS endpoints public, and where are they documented?

## 9. Skill design

### Files

```
cloud/gthost/
  gthost_server.py        # CLI
  test_gthost_server.py   # unittest, mocked HTTP
  SKILL.md
```

Reuses `lib/cloud`: `http_json`, `HTTPError`, `parse_ttl` (ISO8601 parsing), `manifest` (expiry tracking). One shared change: `http_json` gained `follow_redirects`. It first defaulted to `True`; since 2026-12-29 it defaults to `False` for every skill, and GTHost still passes it explicitly. No cloud-init: the API has no field for it.

### Commands

| Group | Commands |
|---|---|
| Public or signed | `regions`, `catalog` |
| Signed read | `test`, `os-options`, `list`, `show`, `order-status`, `order-label`, `ipmac`, `ipmi-ip` |
| Order | `quote`, `buy` (dry run), `reconcile`, `verify-order` |
| Local | `manifest` |

No `destroy` or `reap`: the API cannot cancel. The manifest only reminds.

### Choices

- Standard library signing, so no JWT dependency.
- Quotes live in `$XDG_STATE_HOME/cloudlib/gthost-quotes/`, mode 0600.
- `verify-order` allows 31 days for a month and 6 hours of slack, to avoid false alarms until the real expiry format is seen.
- Requests never follow redirects. A 3xx is reported as an error, so neither the token nor the request goes anywhere else.

## 10. Open questions for the owner

1. Can a sub-user create its own API key, and do the sub-user permissions apply to it?
2. Should live ordering ever be added, or is "quote here, buy in the panel" enough? The latter is recommended until auto-renew is understood.
3. Settled: dedicated only. VPS goes to DigitalOcean.
4. Settled by observed pricing: USD, no tax, total equal to list.
5. Is a typical per-purchase cap wanted as a fixed environment setting in addition to `--max-total`?
6. Settled: no GTHost VPS management; VPS goes to DigitalOcean.

## 11. Panel findings, 2026-11-28

From a logged-in session driven by the owner, recorded as request shapes and page labels only. This replaces earlier unknowns where they differ.

- **API keys:** the create form takes only a label. Keys can be rotated or revoked. There is no permission, scope or spending limit setting, so treat any account key as able to order.
- **API IP whitelist:** the profile page restricts API access by address or CIDR. Use it for every key.
- **Sub-users:** need a separate email. Settings include Buy/Change/Cancel, Renew servers, Server hardware control, Top-up balance, Manage tickets, Manage abuse, Receive email and per-server assignment. Whether a sub-user gets an API key bound by these is unverified.
- **Balance:** 0.00 USD at capture, with saved cards. The panel says the balance is not charged automatically. The API pays from balance (documented), so a zero balance should block API orders (inferred; check bonus credit too).
- **Auto-renew:** a server's order page has Cancel Auto-renewal and Cancel Server. Renewal data is a card subscription (`hasSubscription`, `subscription_id`, `nextRenewalDate`, `subscriptionCard`). Inferred: a balance-paid order has no subscription. Confirm on the first real order.
- **Order page:** 1 to 10 days, or 1, 3, 6 or 12 months. Access by SSH key (saved keys selectable) or password. A countdown of about 15 minutes suggests opening the page reserves the server.
- **Term ids:** panel term records carry `id`, `count` and `monthly` as separate fields. Values were not recorded.
- **Web flow:** prepare, confirm, cart, agreement, payment. A cart item can be cancelled.
- **Panel-only endpoints:** `/en/api2/angular/*` and `/en/servers/api/*` use the login session. The skill does not call them.
- **Not seen:** how root credentials are delivered.
