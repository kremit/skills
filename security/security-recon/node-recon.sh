#!/usr/bin/env bash
# Read-only Node.js exposure check over key-based SSH: finds node projects, works out which
# node each one runs on, and flags long-running services on unfixed or stale node.
# Usage: node-recon.sh [-p profile] [-P path]... host [host...]
set -u

SKILL_DIR=$(cd "$(dirname "$0")" && pwd)
PROFILE="node-2026-10"
PATHS=()

usage()
{
	echo "usage: $0 [-p profile] [-P search-path]... host [host...]   (default path /var/www/hosted)" >&2
	exit 2
}

while getopts "p:P:h" opt; do
	case $opt in
		p) PROFILE=$OPTARG ;;
		P) PATHS+=("$OPTARG") ;;
		*) usage ;;
	esac
done
shift $((OPTIND - 1))
[[ $# -ge 1 ]] || usage
((${#PATHS[@]})) || PATHS=(/var/www/hosted)

[[ -f $PROFILE ]] || PROFILE="$SKILL_DIR/profiles/$PROFILE.conf"
[[ -f $PROFILE ]] || { echo "profile not found: $PROFILE" >&2; exit 2; }
# shellcheck source=/dev/null
. "$PROFILE"

REPO=$(git -C "$SKILL_DIR" rev-parse --show-toplevel 2>/dev/null)
if [[ -n $REPO && $(git rev-parse --show-toplevel 2>/dev/null) == "$REPO" ]]; then
	OUT=./tmp/security-recon
else
	OUT=./security-recon
fi

# -----
# Remote collection. Runs under `bash -s`; only reads. Never runs npm, pnpm, yarn or pm2.
read -r -d '' REMOTE <<'RSCRIPT'
set -u
export LC_ALL=C
PY=$(command -v python3 || command -v python)
nver() { "$1" -v 2>/dev/null | tr -d 'v'; }

echo "HOST=$(hostname -f 2>/dev/null || hostname)"
echo "WHOAMI=$(id -un)"

# System node, its package, and whether it links the system brotli
SYSNODE=$(command -v node 2>/dev/null)
echo "SYS_NODE=${SYSNODE:-none} $( [ -n "$SYSNODE" ] && nver "$SYSNODE")"
for n in /usr/bin/node-[0-9]* /usr/local/bin/node; do
	[ -x "$n" ] && echo "ALT_NODE=$n $(nver "$n")"
done
if command -v rpm >/dev/null; then
	rpm -q --qf 'SYS_PKG=%{NAME} %{VERSION}-%{RELEASE} %{VENDOR}\n' nodejs 2>/dev/null | grep -v 'not installed'
	rpm -q --qf 'LIBBROTLI=%{VERSION}-%{RELEASE}\n' libbrotli brotli 2>/dev/null | grep -v 'not installed' | head -1
	rpm -q --changelog libbrotli 2>/dev/null | head -n 1 | sed 's/^/BROTLI_CL /'
fi
if [ -n "$SYSNODE" ]; then
	R=$(readlink -f "$SYSNODE")
	{ ldd "$R"; ldd "$(ldd "$R" | awk '/libnode/{print $3}')" 2>/dev/null; } 2>/dev/null | grep -q libbrotli \
		&& echo "SYS_BROTLI=shared" || echo "SYS_BROTLI=bundled"
	"$SYSNODE" -p '"SYS_BROTLI_VER="+process.versions.brotli' 2>/dev/null
	echo "SYS_NODE_MTIME=$(stat -c %Y "$R")"
fi

# Running node-family processes: exe, version, cwd, start time
# match on the first word of args: pm2 and node apps rewrite their comm/title
ps -eo pid=,user:32=,lstart=,args= 2>/dev/null | while read -r pid user d1 d2 d3 d4 d5 args; do
	first=${args%% *}
	case "${first##*/}" in node|nodejs|node-[0-9]*|npm|npm-cli.js|pnpm|yarn|PM2) ;; *) continue ;; esac
	start=$(date -d "$d1 $d2 $d3 $d4 $d5" +%s 2>/dev/null)
	exe=$(readlink "/proc/$pid/exe" 2>/dev/null)
	cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)
	ver=""
	case "$exe" in
		*" (deleted)") ver="deleted" ;;
		"") ;;
		*) ver=$(nver "$exe") ;;
	esac
	printf 'PROC\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$pid" "$user" "${start:-0}" "${exe:-?}" "${ver:-?}" "${cwd:-?}" "$args"
done

# systemd units that run node-family commands, with their working directory
systemctl list-units --type=service --state=running --no-legend --plain 2>/dev/null | awk '{print $1}' | while read -r u; do
	x=$(systemctl show "$u" -p ExecStart -p WorkingDirectory -p User 2>/dev/null)
	grep -qE 'path=[^ ;]*/(node|npm|pnpm|yarn|pm2)[^/ ;]*( |;)' <<< "$x" || continue
	wd=$(sed -n 's/^WorkingDirectory=//p' <<< "$x")
	us=$(sed -n 's/^User=//p' <<< "$x")
	printf 'UNIT\t%s\t%s\t%s\n' "$u" "${us:-root}" "$wd"
done

# Projects: package.json under the search paths, plus the cwd of running node processes
{
	for p in $SEARCH_PATHS; do
		[ -d "$p" ] && timeout 60 find "$p" -maxdepth 3 -name package.json -not -path '*/node_modules/*' 2>/dev/null
	done
	ps -eo pid=,args= 2>/dev/null | awk '{n=$2; sub(/.*\//,"",n)} n ~ /^(node|nodejs|npm|pnpm|yarn)/ {print $1}' | while read -r pid; do
		c=$(readlink "/proc/$pid/cwd" 2>/dev/null) && [ -f "$c/package.json" ] && echo "$c/package.json"
	done
} | sort -u | while read -r pj; do
	dir=${pj%/package.json}
	owner=$(stat -c %U "$dir" 2>/dev/null)
	scripts=""; engines=""
	if [ -n "$PY" ]; then
		scripts=$("$PY" -c 'import json,sys
d=json.load(open(sys.argv[1]))
print(" ".join(sorted((d.get("scripts") or {}).keys())))' "$pj" 2>/dev/null)
		engines=$("$PY" -c 'import json,sys
d=json.load(open(sys.argv[1]))
print(((d.get("engines") or {}).get("node") or "") + "|" + ((d.get("volta") or {}).get("node") or ""))' "$pj" 2>/dev/null)
	fi
	pin=""
	for f in .nvmrc .node-version; do [ -r "$dir/$f" ] && pin="$f:$(head -c 40 "$dir/$f" | tr -d ' \n')"; done
	[ -r "$dir/.tool-versions" ] && grep -q '^nodejs ' "$dir/.tool-versions" && pin=".tool-versions:$(awk '/^nodejs /{print $2}' "$dir/.tool-versions")"
	eco=$(ls "$dir"/ecosystem.config.* 2>/dev/null | head -1)
	# Per-user node managers, readable only as root or the owner
	mgr=""
	home=$(getent passwd "$owner" | cut -d: -f6)
	if [ -n "$home" ] && [ -r "$home" ]; then
		[ -r "$home/.nvm/alias/default" ] && mgr="$mgr nvm-default:$(cat "$home/.nvm/alias/default")"
		for d in "$home"/.nvm/versions/node/v* "$home"/.volta/tools/image/node/* "$home"/.local/share/fnm/node-versions/v* \
			"$home"/.asdf/installs/nodejs/* "$home"/.local/share/mise/installs/node/* "$home"/n/n/versions/node/*; do
			[ -d "$d" ] && mgr="$mgr ${d#$home/}"
		done
	elif [ -n "$home" ]; then
		mgr="unreadable"
	fi
	printf 'PROJ\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$dir" "${owner:-?}" "$scripts" "$engines" "$pin" "${eco##*/}" "${mgr# }"
done
true
RSCRIPT

# -----
# Local evaluation

# Prints fixed, needs-fix, eol or unknown for a node version
node_rule()
{
	local v=$1 maj f
	[[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo unknown; return; }
	maj=${v%%.*}
	((maj <= NODE_EOL_MAX || maj % 2)) && { echo eol; return; }
	for f in $NODE_FIXED; do
		if [[ ${f%%.*} == "$maj" ]]; then
			[[ $(printf '%s\n%s\n' "$f" "$v" | sort -V | head -1) == "$f" ]] && echo fixed || echo needs-fix
			return
		fi
	done
	echo unknown
}

# Prints fixed, needs-fix or unknown for a libbrotli version
brotli_rule()
{
	local v=${1%%-*} f
	for f in $BROTLI_FIXED; do
		if [[ ${f%.*} == "${v%.*}" ]]; then
			[[ $(printf '%s\n%s\n' "$f" "$v" | sort -V | head -1) == "$f" ]] && echo fixed || echo needs-fix
			return
		fi
	done
	echo unknown
}

evaluate()
{
	local rep=$1 sysver sysbr libbr mtime
	sysver=$(sed -n 's/^SYS_NODE=[^ ]* //p' "$rep")
	sysbr=$(sed -n 's/^SYS_BROTLI=//p' "$rep")
	libbr=$(sed -n 's/^LIBBROTLI=//p' "$rep")
	mtime=$(sed -n 's/^SYS_NODE_MTIME=//p' "$rep")
	printf '  system node %s: %s' "${sysver:-none}" "$(node_rule "${sysver:-x}")"
	if [[ $sysbr == shared ]]; then
		printf ', links system libbrotli %s: %s' "${libbr:-?}" "$(brotli_rule "${libbr:-0}")"
	elif [[ -n $sysbr ]]; then
		printf ', bundled brotli (follows the node version)'
	fi
	echo
	awk -F'\t' '$1=="PROJ"' "$rep" | while IFS=$'\t' read -r _ dir owner scripts engines pin eco mgr; do
		local svc="" why="" ver="" src="" s procs units stale="" r runas
		# Long-running evidence: a live process, a systemd unit, a pm2 ecosystem, or a non-build script
		procs=$(awk -F'\t' -v d="$dir" '$1=="PROC" && ($7==d || index($8, d"/")) {print}' "$rep")
		units=$(awk -F'\t' -v d="$dir" '$1=="UNIT" && $4==d {print $2}' "$rep")
		[[ -n $procs ]] && { svc=yes; why="running"; }
		[[ -n $units ]] && { svc=yes; why="$why unit:$(tr '\n' ' ' <<< "$units" | sed 's/ $//')"; }
		[[ -n $eco ]] && { svc=yes; why="$why $eco"; }
		if [[ -z $svc ]]; then
			for s in $scripts; do
				grep -qiE "$NODE_BUILD_SCRIPTS" <<< "$s" || { svc=maybe; why="script:$s"; break; }
			done
		fi
		why=${why# }
		# the account that actually runs it, which can differ from the directory owner
		runas=$(awk -F'\t' '{print $3}' <<< "$procs" | sort -u | tr '\n' ',' | sed 's/,$//')
		[[ -n $runas && $runas != "$owner" ]] && owner="$owner, runs as $runas"
		# Version: the running exe wins, then a pin, then the owner's managers, then system node
		if [[ -n $procs ]]; then
			ver=$(awk -F'\t' '$6 ~ /^[0-9]/ {print $6; exit}' <<< "$procs")
			[[ -n $ver ]] && src="running exe"
			grep -q $'\tdeleted\t' <<< "$procs" && stale="binary replaced since start"
			if [[ -z $ver && -n $mtime ]]; then
				while IFS=$'\t' read -r _ _ _ start _ _ _ args; do
					if [[ $args == node\ * || $args == "PM2 "* ]] && ((start > 0 && start < mtime)); then
						stale="started before system node was updated"
					fi
				done <<< "$procs"
				ver=$sysver; src="system node (exe unreadable)"
			fi
		fi
		[[ -z $ver && -n $pin ]] && { ver=${pin#*:}; ver=${ver#v}; src=$pin; }
		if [[ -z $ver && $mgr == *nvm-default:* ]]; then
			ver=$(sed -E 's/.*nvm-default:v?([^ ]+).*/\1/' <<< "$mgr"); src="owner nvm default"
		fi
		[[ -z $ver ]] && { ver=$sysver; src="system node"; }
		r=$(node_rule "$ver")
		[[ -n $stale && $r == fixed ]] && r="restart needed"
		[[ -n $stale && $r != fixed && $r != "restart needed" ]] && r="$r, restart needed"
		[[ $sysbr == shared && $src == system* && $(brotli_rule "${libbr:-0}") == needs-fix ]] && r="$r, libbrotli needs-fix"
		case $svc in
			yes) printf '  SERVICE %s  owner=%s  node %s (%s): %s  [%s]%s\n' "$dir" "$owner" "$ver" "$src" "$r" "$why" "${stale:+  ($stale)}" ;;
			maybe) printf '  maybe   %s  owner=%s  node %s (%s): %s  [%s]\n' "$dir" "$owner" "$ver" "$src" "$r" "$why" ;;
			*) printf '  build   %s  owner=%s  node %s (%s): not a service\n' "$dir" "$owner" "$ver" "$src" ;;
		esac
		[[ $mgr == unreadable && $owner == svc-* ]] && printf '          %s home unreadable: run as root or the owner to see nvm/volta/fnm\n' "$owner"
	done
}

for host in "$@"; do
	[[ $host =~ ^[A-Za-z0-9._@:-]+$ ]] || { echo "$host: bad name"; continue; }
	dir="$OUT/${host//[@:]/_}"
	mkdir -p "$dir"
	rep="$dir/node-report.txt"
	printf 'SEARCH_PATHS=%q\n%s\n' "${PATHS[*]}" "$REMOTE" |
		ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
			-o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
			"$host" 'bash -s' > "$rep" 2>&1
	if ! grep -q '^HOST=' "$rep"; then
		echo "$host: no access  ($(tail -1 "$rep"))"
		continue
	fi
	echo "$host: $(sed -n 's/^HOST=//p' "$rep")  ($rep)"
	evaluate "$rep"
done
exit 0
