#!/usr/bin/env bash
# Quick read-only package and PHP config check over key-based SSH.
# Usage: quick.sh host [host...]   prints one TSV line per host
set -u

[[ $# -ge 1 ]] || { echo "usage: $0 host [host...]" >&2; exit 2; }

read -r -d '' REMOTE <<'RSCRIPT'
export LC_ALL=C
q() { rpm -q --qf '%{VERSION}-%{RELEASE}' "$1" 2>/dev/null || echo none; }
ini() { php -r "echo ini_get('$1');" 2>/dev/null; }
printf '%s\t' "$(hostname -f 2>/dev/null || hostname)"
printf '%s\t' "$(. /etc/os-release 2>/dev/null; echo "$ID $VERSION_ID")"
printf '%s\t' "$(php -v 2>/dev/null | head -1 | awk '{print $2}')"
printf '%s\t' "$(q php-common)"
printf '%s\t' "$(rpm -q --changelog php-common 2>/dev/null | grep -cE 'CVE-2026-10961[89]')"
printf '%s\t' "$(ini session.upload_progress.enabled)"
printf '%s\t' "$(ini post_max_size)"
printf '%s\t' "$(ini upload_max_filesize)"
printf '%s\t' "$(q httpd)"
printf '%s\t' "$(httpd -v 2>/dev/null | sed -n 's/^Server version: //p')"
printf '%s\t' "$(q ca-certificates)"
printf '%s\n' "$(q openssl)"
RSCRIPT

printf 'target\thostname\tos\tphp\tphp-common\tcve_in_changelog\tupload_progress\tpost_max\tupload_max\thttpd_rpm\thttpd_v\tca-certificates\topenssl\n'
for host in "$@"; do
	out=$(ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
		-o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
		"$host" 'bash -s' <<< "$REMOTE" 2>&1)
	if [[ $? -ne 0 || $out != *$'\t'* ]]; then
		printf '%s\tERROR: %s\n' "$host" "$(tail -1 <<< "$out")"
	else
		printf '%s\t%s\n' "$host" "$out"
	fi
done
