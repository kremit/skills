#!/usr/bin/env bash
# Check that a DNS-01 cert can be issued with acme.sh before asking a CA for it.
# Prints what is missing and the exact fix. Never prints credential values.
#
# Usage: preflight.sh -D DNS_API [-a ALIAS_ZONE] [-c CA] [-r RESOLVER] DOMAIN [DOMAIN...]
#   -D: (required) acme.sh DNS API, e.g. dns_cloudns, dns_cf, dns_dgon
#   -a: (optional) zone that holds the challenge records through a CNAME alias
#   -c: (optional) CA to check CAA against: letsencrypt (default), zerossl, google, sslcom, actalis
#   -r: (optional) resolver for the DNS checks, default 1.1.1.1
#   -h: show this help
#   DOMAIN: (required) one or more names, all on one SAN cert
#
# Checks: acme.sh and the DNS API are installed, which of the API's credential variables
# are set (environment or SAVED_ in account.conf), the _acme-challenge CNAME for each
# DOMAIN when -a is given, and CAA. The last line is the -d/--domain-alias arguments
# for acme.sh --issue. Exit 0 when nothing is missing, 1 otherwise.
#
# Example:
#   preflight.sh -D dns_cloudns -a _acme-alias.example.net '*.gis.example.com' gis.example.com
set -euo pipefail

usage() { sed -n '2,/^set /{/^#/s/^# \{0,1\}//p}' "$0"; }
die() { echo "error: $*" >&2; exit 2; }

DNS_API=""
ALIAS_ZONE=""
CA=letsencrypt
RESOLVER=1.1.1.1

while getopts "D:a:c:r:h" opt; do
	case $opt in
		D) DNS_API="$OPTARG" ;;
		a) ALIAS_ZONE="$OPTARG" ;;
		c) CA="$OPTARG" ;;
		r) RESOLVER="$OPTARG" ;;
		h) usage; exit 0 ;;
		*) usage >&2; exit 2 ;;
	esac
done
shift $((OPTIND - 1))

(( $# )) || { usage >&2; die "no DOMAIN given"; }
[[ -n $DNS_API ]] || die "DNS API not set (-D)"
command -v dig >/dev/null || die "dig is required (bind-utils or dnsutils)"
case $CA in
	letsencrypt) CAA_ID=letsencrypt.org ;;
	zerossl) CAA_ID=sectigo.com ;;
	google) CAA_ID=pki.goog ;;
	sslcom) CAA_ID=ssl.com ;;
	actalis) CAA_ID=actalis.it ;;
	*) die "unknown CA '$CA' (letsencrypt, zerossl, google, sslcom, actalis)" ;;
esac

HOME_DIR="${LE_WORKING_DIR:-$HOME/.acme.sh}"
ACME="$HOME_DIR/acme.sh"
CONF="${ACCOUNT_CONF_PATH:-$HOME_DIR/account.conf}"
fail=0
ok() { echo "  ok    $*"; }
bad() { echo "  FIX   $*"; fail=1; }

# ----- acme.sh and the DNS API

echo "acme.sh"
if [[ -x $ACME ]]; then
	ok "$("$ACME" --version 2>/dev/null | tail -1) at $ACME"
	ca="$(grep -oP "^DEFAULT_ACME_SERVER='\K[^']+" "$CONF" 2>/dev/null || true)"
	if [[ -n $ca ]]; then ok "default CA: $ca"; else echo "  note  no default CA set; acme.sh falls back to ZeroSSL"; fi
else
	bad "not installed at $ACME"
fi

echo "DNS API $DNS_API"
plugin="$HOME_DIR/dnsapi/$DNS_API.sh"
if [[ -f $plugin ]]; then
	# Credential names come from the plugin's own dns_<name>_info block.
	vars="$(sed -n "/^${DNS_API}_info='/,/^'/p" "$plugin" | grep -oE '^ +[A-Za-z][A-Za-z0-9_]+' | tr -d ' ' || true)"
	if [[ -z $vars ]]; then
		echo "  note  plugin lists no variables; see its header or the acme.sh dnsapi wiki"
	fi
	nset=0
	for v in $vars; do
		if [[ -n ${!v:-} ]]; then ok "$v (environment)"; nset=$((nset + 1))
		elif grep -q "^SAVED_$v=" "$CONF" 2>/dev/null; then ok "$v (saved in account.conf)"; nset=$((nset + 1))
		else echo "  unset $v"
		fi
	done
	if [[ -n $vars ]] && (( nset == 0 )); then
		bad "no credentials set for $DNS_API; export them or add SAVED_<VAR>='...' lines to $CONF"
	else
		echo "  note  the plugin needs one complete set of the variables above; unset optional or alternate ones are fine"
	fi
	sed -n "/^${DNS_API}_info='/,/^'/p" "$plugin" | grep -E '^Docs:' | sed 's/^/  /' || true
elif [[ -x $ACME ]]; then
	bad "no plugin $plugin; list them with: ls $HOME_DIR/dnsapi"
fi

# ----- challenge CNAMEs

args=()
echo "challenge records"
for d in "$@"; do
	base="${d#\*.}"
	if [[ -n $ALIAS_ZONE ]]; then
		alias="$base.$ALIAS_ZONE"
		got="$(dig +short @"$RESOLVER" CNAME "_acme-challenge.$base" | sed 's/\.$//')"
		if [[ $got == "$alias" ]]; then
			ok "_acme-challenge.$base -> $alias"
		else
			bad "add to the zone for $base:  _acme-challenge.$base.  CNAME  $alias."
		fi
		args+=(-d "$d" --domain-alias "$alias")
	else
		got="$(dig +short @"$RESOLVER" CNAME "_acme-challenge.$base" | sed 's/\.$//')"
		[[ -n $got ]] && echo "  note  _acme-challenge.$base is a CNAME to $got; the DNS API must manage that zone, or use -a"
		args+=(-d "$d")
	fi
done

# ----- CAA: the closest name up the tree with a record applies

echo "CAA ($CA: $CAA_ID)"
for d in "$@"; do
	name="${d#\*.}"
	caa=""
	while :; do
		caa="$(dig +short @"$RESOLVER" CAA "$name")"
		[[ -n $caa ]] && break
		[[ $name == *.*.* ]] || break
		name="${name#*.}"
	done
	if [[ -z $caa ]]; then
		ok "$d: no CAA, any CA may issue"
		continue
	fi
	# Wildcards use issuewild when the record set has it, otherwise issue.
	tag=issue
	[[ $d == \*.* ]] && grep -q ' issuewild ' <<<"$caa" && tag=issuewild
	if grep -qE " $tag \"$CAA_ID[;\"]" <<<"$caa"; then
		ok "$d: CAA at $name allows $CAA_ID"
	else
		bad "$d: CAA at $name doesn't allow $CAA_ID ($tag); add:  $name.  CAA  0 $tag \"$CAA_ID\""
	fi
done

echo
printf 'issue args:'
printf ' %q' "${args[@]}"
echo
exit $fail
