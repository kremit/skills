#!/usr/bin/env bash
# Reload command for acme.sh --install-cert: test the config, reload, then confirm the
# server sends the cert acme.sh just installed. Exits non-zero on any failure, which
# acme.sh logs as a reload error.
#
# Usage: reload.sh [-t TEST_CMD] [-r RELOAD_CMD] [-n SNI] [-H HOST] [-P PORT] CERT_FILE
#   CERT_FILE: (required) the installed cert or full chain, used to compare expiry dates
#   -t: (optional) config test command, default "apachectl configtest"
#   -r: (optional) reload command, default "systemctl reload httpd"
#   -n: (optional) SNI name for the check, default the cert's first DNS name without "*."
#   -H: (optional) host to connect to, default 127.0.0.1
#   -P: (optional) port, default 443
#   -h: show this help
#
# Example:
#   acme.sh --install-cert -d '*.gis.example.com' --ecc \
#     --fullchain-file /etc/pki/tls/certs/wildcard.gis.example.com.crt \
#     --key-file /etc/pki/tls/private/wildcard.gis.example.com.key \
#     --reloadcmd "bash /usr/local/sbin/acme-reload.sh /etc/pki/tls/certs/wildcard.gis.example.com.crt"
#   With nginx: -t "nginx -t" -r "systemctl reload nginx"
set -euo pipefail

usage() { sed -n '2,/^set /{/^#/s/^# \{0,1\}//p}' "$0"; }
die() { echo "error: $*" >&2; exit 1; }

TEST_CMD="apachectl configtest"
RELOAD_CMD="systemctl reload httpd"
SNI=""
HOST=127.0.0.1
PORT=443

while getopts "t:r:n:H:P:h" opt; do
	case $opt in
		t) TEST_CMD="$OPTARG" ;;
		r) RELOAD_CMD="$OPTARG" ;;
		n) SNI="$OPTARG" ;;
		H) HOST="$OPTARG" ;;
		P) PORT="$OPTARG" ;;
		h) usage; exit 0 ;;
		*) usage >&2; exit 2 ;;
	esac
done
shift $((OPTIND - 1))

(( $# == 1 )) || { usage >&2; die "give exactly one CERT_FILE"; }
CERT="$1"
[[ -s $CERT ]] || die "$CERT not found or empty"

if [[ -z $SNI ]]; then
	SNI="$(openssl x509 -in "$CERT" -noout -text | grep -A1 "Subject Alternative Name" | grep -oE 'DNS:[^, ]+' | head -1 | cut -d: -f2)"
	SNI="${SNI#\*.}"
fi
[[ -n $SNI ]] || die "no SNI name found in $CERT; pass -n"

bash -c "$TEST_CMD" || die "config test failed; server not reloaded, it keeps serving the old cert"
bash -c "$RELOAD_CMD" || die "reload failed"

want="$(openssl x509 -in "$CERT" -noout -enddate)"
got=""
for _ in 1 2 3 4 5; do
	sleep 1
	got="$(openssl s_client -connect "$HOST:$PORT" -servername "$SNI" </dev/null 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null || true)"
	[[ $got == "$want" ]] && break
done

if [[ $got == "$want" ]]; then
	echo "OK: $SNI at $HOST:$PORT serves the new cert ($want)"
else
	die "$SNI at $HOST:$PORT serves '${got:-nothing}', expected '$want'"
fi
