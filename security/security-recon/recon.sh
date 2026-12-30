#!/usr/bin/env bash
# Read-only security recon of one or more hosts over key-based SSH.
# Usage: recon.sh [-p profile[,profile]] [-d days] [-m mountpoint] [-o outdir] host [host...]
set -u

SKILL_DIR=$(cd "$(dirname "$0")" && pwd)
PROFILE=""
DAYS=7
MOUNT=""
OUT=""

usage()
{
	echo "usage: $0 [-p profile[,profile]] [-d days] [-m mountpoint] [-o outdir] host [host...]" >&2
	exit 2
}

while getopts "p:d:m:o:h" opt; do
	case $opt in
		p) PROFILE=$OPTARG ;;
		d) DAYS=$OPTARG ;;
		m) MOUNT=$OPTARG ;;
		o) OUT=$OPTARG ;;
		*) usage ;;
	esac
done
shift $((OPTIND - 1))
[[ $# -ge 1 ]] || usage
[[ $DAYS =~ ^[0-9]+$ ]] || usage

# Profiles: names in profiles/ or paths, comma separated; a php and an httpd profile can combine
PROFILE_NAME="none"; PROFILE_FIXED=""; PROFILE_EOL=""; PROFILE_TELL_CMD=""; PROFILE_CVES=""
PROFILE_TELL_TRUSTED=0; PROFILE_PROC_IOC='/dev/tcp'; PROFILE_PARENTS='php-fpm|php-cgi|httpd|apache2|nginx'
# Web stack: packages always inventoried; a profile adds CVE ids to look for and the upstream httpd fix
STACK_PKGS="httpd mod_http2 libnghttp2 nghttp2 apache2 apache2-bin libnghttp2-14"
STACK_CVES=""; STACK_HTTPD_FIXED=""
NAMES=()
IFS=, read -ra PLIST <<< "$PROFILE"
for pf in "${PLIST[@]}"; do
	[[ -f $pf ]] || pf="$SKILL_DIR/profiles/$pf.conf"
	[[ -f $pf ]] || { echo "profile not found: $pf" >&2; exit 2; }
	# shellcheck source=/dev/null
	. "$pf"
	NAMES+=("$PROFILE_NAME")
done
[[ ${#NAMES[@]} -gt 0 ]] && PROFILE_NAME=$(IFS=,; echo "${NAMES[*]}")
STACK_CVE_RE=$(tr -s ' ' '|' <<< "$STACK_CVES" | sed 's/^|//; s/|$//')

# Output dir: -o, else tmp/security-recon inside this repo, else ./security-recon
REPO=$(git -C "$SKILL_DIR" rev-parse --show-toplevel 2>/dev/null)
if [[ -n $OUT ]]; then
	:
elif [[ -n $REPO && $(git rev-parse --show-toplevel 2>/dev/null) == "$REPO" ]]; then
	OUT=./tmp/security-recon
else
	OUT=./security-recon
fi

# -----
# Remote checks. Runs under `bash -s`; only reads.
read -r -d '' REMOTE <<'RSCRIPT'
set -u
export LC_ALL=C
S() { echo; echo "=== $1"; }
SU() { if sudo -n true 2>/dev/null; then sudo -n "$@"; else "$@"; fi; }
WEBROOTS="/var/www /srv/www /srv/http /usr/share/nginx/html /home/*/public_html"

S "host"
hostname; id -un; date -u +%FT%TZ
sudo -n true 2>/dev/null && echo "sudo: yes" || echo "sudo: no (partial results)"

S "os"
cat /etc/os-release 2>/dev/null | grep -E '^(NAME|VERSION_ID|ID)='; uname -r

S "php packages"
if command -v rpm >/dev/null; then
	rpm -qa 'php*' --qf '%{NAME} %{VERSION}-%{RELEASE}\n' 2>/dev/null | sort
	command -v dnf >/dev/null && timeout 60 dnf -q -C --assumeno module list --enabled php </dev/null 2>/dev/null
elif command -v dpkg-query >/dev/null; then
	dpkg-query -W -f='${Package} ${Version}\n' 'php*' 2>/dev/null | grep -v ' $'
fi

S "php version"
PHPV=$(php -r 'echo PHP_VERSION;' 2>/dev/null)
php -v 2>/dev/null | head -1
echo "PHPVER=${PHPV:-none}"

S "patch tell"
if [ -n "${TELL_CMD:-}" ]; then
	T=$(eval "$TELL_CMD" 2>/dev/null)
	echo "${T:-<no output>}"
	[ -n "$T" ] && echo "TELL=present" || echo "TELL=absent"
fi
S "php changelog"
# Vendor RPMs may backport without a full version bump; the changelog names the real fix
for p in $(rpm -qa --qf '%{NAME}\n' '*php-common' 2>/dev/null); do
	CL=$(rpm -q --changelog "$p" 2>/dev/null | head -n 200)
	echo "CHANGELOG_TOP $p: $(head -n 1 <<< "$CL")"
	head -n 2 <<< "$CL" | sed 's/^/  /'
	V=$(head -n 1 <<< "$CL" | grep -oE ' - [0-9]+\.[0-9]+\.[0-9]+' | tr -d ' -')
	[ -n "$V" ] && echo "CLVER=$V"
	[ -n "${CVES:-}" ] && grep -qE "$CVES" <<< "$CL" && echo "CHANGELOG_CVE=yes $p"
done

S "ini mitigations"
# CLI values first, then what the SAPIs actually load: fpm pools, httpd, php.ini and php.d, Remi SCL paths
php -i 2>/dev/null | grep -E '^(session.upload_progress.enabled|upload_max_filesize|post_max_size|memory_limit|fatal_error_backtraces) ' | sed 's/^/INI_CLI /'
SU grep -rHE '^\s*[^;#]*(session\.upload_progress\.enabled|upload_max_filesize|post_max_size|memory_limit)' \
	/etc/php.ini /etc/php.d /etc/php-fpm.d /etc/opt/remi/*/php.ini /etc/opt/remi/*/php.d /etc/opt/remi/*/php-fpm.d \
	/etc/httpd/conf.d /etc/httpd/conf /etc/php/*/fpm /etc/php/*/apache2 2>/dev/null | sed 's/^/INI_CONF /' | head -60

S "sapis"
ps -eo user,pid,args | grep -E '[p]hp-fpm|[p]hp-cgi|[h]ttpd|[a]pache2|[n]ginx|[l]sphp|[f]rankenphp' | head -40
for f in /etc/httpd/conf.modules.d/*php* /etc/apache2/mods-enabled/php*.load; do
	[ -e "$f" ] && grep -H -E '^\s*LoadModule' "$f"
done
command -v httpd >/dev/null && httpd -M 2>/dev/null | grep -i php
command -v apache2ctl >/dev/null && apache2ctl -M 2>/dev/null | grep -i php

S "web stack"
# httpd, mod_http2 and libnghttp2 ship and get fixed separately; vendor changelogs name backported CVEs
command -v httpd >/dev/null && echo "HTTPD_V=$(httpd -v 2>/dev/null | grep -oE 'Apache/[0-9.]+' | cut -d/ -f2)"
command -v apache2 >/dev/null && echo "HTTPD_V=$(apache2 -v 2>/dev/null | grep -oE 'Apache/[0-9.]+' | cut -d/ -f2)"
for p in $STACK_PKGS; do
	if command -v rpm >/dev/null && rpm -q "$p" >/dev/null 2>&1; then
		echo "STACKPKG $(rpm -q --qf '%{NAME} %{VERSION}-%{RELEASE}' "$p")"
		CL=$(rpm -q --changelog "$p" 2>/dev/null)
	elif command -v dpkg-query >/dev/null && dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'ok installed'; then
		echo "STACKPKG $p $(dpkg-query -W -f='${Version}' "$p")"
		CL=$(zcat "/usr/share/doc/$p/changelog.Debian.gz" 2>/dev/null)
	else
		continue
	fi
	echo "STACKCL $p: $(head -n 1 <<< "$CL")"
	[ -n "${STACK_CVE_RE:-}" ] && grep -oE "$STACK_CVE_RE" <<< "$CL" | sort -u | sed "s/^/STACK_CVE $p /"
done

S "httpd http2"
# HTTP/2 exposure needs mod_http2 loaded and h2/h2c listed in Protocols
H2MOD=no
{ httpd -M 2>/dev/null || apache2ctl -M 2>/dev/null; } | grep -q http2_module && H2MOD=yes
echo "H2_MODULE=$H2MOD"
SU grep -rhE '^\s*Protocols\s' /etc/httpd /etc/apache2 2>/dev/null | sed 's/^\s*/H2_PROTOCOLS /' | sort -u
grep -qE '^H2_PROTOCOLS .*\bh2c?\b' <<< "$(SU grep -rhE '^\s*Protocols\s' /etc/httpd /etc/apache2 2>/dev/null | sed 's/^\s*/H2_PROTOCOLS /')" && [ $H2MOD = yes ] && echo "H2=on" || echo "H2=off"

S "listening"
SU ss -tulpnH 2>/dev/null || netstat -tulpn 2>/dev/null

S "suspicious processes"
PSO=$(ps -eo user,pid,ppid,args 2>/dev/null)
# Children of web/PHP processes that are shells, downloaders or interpreters
awk -v par="$PARENTS" 'NR>1 { pid[$2]=$0; pp[$2]=$3; a=$4; sub(/.*\//,"",a); cmd[$2]=a }
	END { for (p in pid) { q=pp[p]; if (q in cmd && cmd[q] ~ par && cmd[p] ~ /^(sh|dash|bash|zsh|ksh|ash|curl|wget|nc|ncat|socat|perl|python[0-9.]*|base64|busybox)$/) print "WEBCHILD " pid[p] } }' <<< "$PSO"
grep -E "$PROC_IOC" <<< "$PSO" | grep -v -E 'grep|awk|recon' | sed 's/^/IOC /'
# only the command itself, not arguments like --socket-path /tmp/x
awk 'NR>1 && $4 ~ /^(\/tmp|\/dev\/shm|\/var\/tmp)\//' <<< "$PSO" | sed 's/^/TMPEXEC /'
for p in /proc/[0-9]*; do
	e=$(readlink "$p/exe" 2>/dev/null) || continue
	# tmp dirs are suspicious; a deleted binary elsewhere is usually a package update still running
	case $e in
		/tmp/*|/dev/shm/*|/var/tmp/*) echo "EXE ${p#/proc/} $e" ;;
		*" (deleted)") echo "EXEDEL ${p#/proc/} $e" ;;
	esac
done 2>/dev/null | head -40

S "recent php files (${DAYS}d, max 200)"
for r in $WEBROOTS; do [ -d "$r" ] && timeout 60 find "$r" -xdev -type f -name '*.php*' -mtime -"$DAYS" 2>/dev/null; done | head -200
S "webshell patterns (max 50)"
for r in $WEBROOTS; do [ -d "$r" ] && timeout 120 grep -rlIE --include='*.php*' \
	'eval\s*\(\s*(base64_decode|gzinflate|str_rot13|\$_(POST|GET|REQUEST|COOKIE))|assert\s*\(\s*\$_(POST|GET|REQUEST)|(system|passthru|shell_exec|proc_open|popen)\s*\(\s*\$_(POST|GET|REQUEST|COOKIE)|preg_replace\s*\(\s*['\''"]/[^'\''"]*/[a-zA-Z]*e[a-zA-Z]*['\''"]' "$r" 2>/dev/null; done | head -50 | sed 's/^/WEBSHELL /'

S "cron and timers (${DAYS}d)"
SU find /etc/cron* /var/spool/cron /var/spool/cron/crontabs -type f -mtime -"$DAYS" 2>/dev/null | sed 's/^/NEWCRON /'
SU find /etc/systemd/system /usr/lib/systemd/system -name '*.timer' -mtime -"$DAYS" 2>/dev/null | sed 's/^/NEWTIMER /'
systemctl list-timers --all --no-pager 2>/dev/null | head -30

S "pending security updates"
if command -v dnf >/dev/null; then
	timeout 120 dnf -q -C --assumeno updateinfo list --security </dev/null 2>/dev/null | head -60
	timeout 120 dnf -q -C --assumeno check-update 'php*' </dev/null 2>/dev/null | grep -E '^php' | sed 's/^/PHPUPD /'
	timeout 120 dnf -q -C --assumeno check-update $STACK_PKGS </dev/null 2>/dev/null | grep -E "^($(tr ' ' '|' <<< "$STACK_PKGS"))\." | sed 's/^/STACKUPD /'
elif command -v yum >/dev/null; then
	# EL7: yum, no modules; cache only, may be stale
	timeout 120 yum -q -C --assumeno updateinfo list security </dev/null 2>/dev/null | head -60
	timeout 120 yum -q -C --assumeno check-update 'php*' </dev/null 2>/dev/null | grep -E '^php' | sed 's/^/PHPUPD /'
	timeout 120 yum -q -C --assumeno check-update $STACK_PKGS </dev/null 2>/dev/null | grep -E "^($(tr ' ' '|' <<< "$STACK_PKGS"))\." | sed 's/^/STACKUPD /'
elif command -v apt >/dev/null; then
	apt list --upgradable 2>/dev/null | grep -i -E 'secur|^php' | head -60 | sed 's/^php/PHPUPD php/'
	apt list --upgradable 2>/dev/null | grep -E "^($(tr ' ' '|' <<< "$STACK_PKGS"))/" | sed 's/^/STACKUPD /'
fi

S "auth"
SU lastb -n 20 2>/dev/null | head -20
last -n 20 2>/dev/null | head -20
SU journalctl -q --since "-${DAYS}d" -u sshd -u ssh --no-pager 2>/dev/null | grep -E 'Failed|Accepted' | tail -30
true
RSCRIPT

# -----
# Mount mode: file checks on a local mount of the remote root
mount_checks()
{
	local m=$1
	echo "=== recent php files (${DAYS}d, max 200, mount $m)"
	for r in var/www srv/www srv/http usr/share/nginx/html; do
		[[ -d $m/$r ]] && timeout 120 find "$m/$r" -type f -name '*.php*' -mtime -"$DAYS" 2>/dev/null
	done | head -200
	echo "=== cron (${DAYS}d)"
	find "$m"/etc/cron* -type f -mtime -"$DAYS" 2>/dev/null | sed 's/^/NEWCRON /'
	echo "=== os"
	grep -E '^(NAME|VERSION_ID)=' "$m/etc/os-release" 2>/dev/null
}

# Version vs profile: prints needs, ok or unknown
version_rule()
{
	local v=$1 f br
	[[ $v == none || -z $PROFILE_FIXED ]] && { echo unknown; return; }
	br=${v%.*}
	for f in $PROFILE_EOL; do
		[[ $br == "$f" || $br == "$f".* ]] && { echo needs; return; }
	done
	for f in $PROFILE_FIXED; do
		if [[ ${f%.*} == "$br" ]]; then
			[[ $(printf '%s\n%s\n' "$f" "$v" | sort -V | head -1) == "$f" ]] && echo ok || echo needs
			return
		fi
	done
	echo unknown
}

verdict()
{
	local rep=$1 out
	out=$(base_verdict "$rep")
	# suspicious never hides the patch state
	if grep -qE '^(WEBCHILD|IOC|TMPEXEC|EXE|WEBSHELL) ' "$rep"; then
		[[ $out == "needs patch" ]] && out="suspicious + needs patch" || out=suspicious
	fi
	# EXEDEL alone is a review item, not a compromise signal
	[[ $out != suspicious* ]] && grep -q '^EXEDEL ' "$rep" && out="$out +review"
	echo "$out"
}

# Web stack vs profile: n/a, clean or open(<missing CVEs>), plus "+upd" for pending stack updates.
# Without profile CVEs: upd or -
stack_verdict()
{
	local rep=$1 v c miss="" upd="" out
	grep -qE '^(STACKPKG|HTTPD_V=[0-9])' "$rep" || { echo n/a; return; }
	grep -q '^STACKUPD ' "$rep" && upd=" +upd"
	if [[ -z $STACK_CVES ]]; then
		[[ -n $upd ]] && echo upd || echo -
		return
	fi
	# an upstream build at or past the fix is fixed; a lower version may still carry a vendor backport
	v=$(grep -m1 '^HTTPD_V=' "$rep" | cut -d= -f2)
	if [[ -n $v && -n $STACK_HTTPD_FIXED ]] && [[ $(printf '%s\n%s\n' "$STACK_HTTPD_FIXED" "$v" | sort -V | head -1) == "$STACK_HTTPD_FIXED" ]]; then
		out=clean
	else
		for c in $STACK_CVES; do
			grep -qE "^STACK_CVE [^ ]+ $c\$" "$rep" || miss="$miss,$c"
		done
		[[ -z $miss ]] && out=clean || out="open(${miss#,})"
	fi
	echo "$out$upd"
}

base_verdict()
{
	local rep=$1 v
	# A changelog naming the CVEs proves a vendor backport, whatever the version says
	grep -q '^CHANGELOG_CVE=yes' "$rep" && { grep -q '^PHPUPD ' "$rep" && echo "needs patch" || echo clean; return; }
	# Prefer the lowest changelog version over PHP_VERSION, so every installed stream must be fixed
	v=$(grep '^CLVER=' "$rep" | cut -d= -f2 | sort -V | head -1)
	[[ -n $v ]] || v=$(grep -m1 '^PHPVER=' "$rep" | cut -d= -f2)
	case $(version_rule "${v:-none}") in
		needs) echo "needs patch" ;;
		ok) grep -q '^PHPUPD ' "$rep" && echo "needs patch" || echo clean ;;
		*)
			# nothing PHP on the box at all
			if [[ $v == none ]] && ! grep -qE '^(php|CLVER=|CHANGELOG_TOP)' "$rep"; then echo "no php"
			elif [[ $PROFILE_TELL_TRUSTED == 1 ]] && grep -q '^TELL=present' "$rep"; then echo clean
			elif grep -q '^PHPUPD ' "$rep"; then echo "needs patch"
			elif [[ $PROFILE_NAME == none ]]; then echo clean
			else echo "unknown/no access"; fi ;;
	esac
}

for host in "$@"; do
	[[ $host =~ ^[A-Za-z0-9._@:-]+$ ]] || { echo "$host: unknown/no access (bad name)"; continue; }
	dir="$OUT/${host//[@:]/_}"
	mkdir -p "$dir"
	rep="$dir/report.txt"
	{
		echo "# security-recon $host profile=$PROFILE_NAME days=$DAYS"
		if [[ -n $MOUNT ]]; then
			mount_checks "$MOUNT"
		else
			printf 'DAYS=%q PARENTS=%q PROC_IOC=%q TELL_CMD=%q CVES=%q STACK_PKGS=%q STACK_CVE_RE=%q\n%s\n' \
				"$DAYS" "$PROFILE_PARENTS" "$PROFILE_PROC_IOC" "$PROFILE_TELL_CMD" "$PROFILE_CVES" "$STACK_PKGS" "$STACK_CVE_RE" "$REMOTE" |
				ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
					-o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
					"$host" 'bash -s' 2>&1
			echo "SSH_RC=$?"
		fi
	} > "$rep"
	if [[ -z $MOUNT ]] && ! grep -q '^=== host' "$rep"; then
		echo "$host: unknown/no access"
	else
		# upload_progress is the review flag: Off in any SAPI config counts, CLI On alone does not
		up="on?"
		grep -qiE 'session\.upload_progress\.enabled\s*(=>?\s*)?(Off|0)\b' "$rep" && up=off
		h2=$(grep -m1 -oE '^H2=(on|off)' "$rep" | cut -d= -f2)
		echo "$host: $(verdict "$rep")  upload_progress=$up  h2=${h2:-?}  stack=$(stack_verdict "$rep")  ($rep)"
	fi
done
