#!/usr/bin/env bash
# poc.sh: scaffold, check, build and test small POC apps (Tauri tray, Android Compose).
# See SKILL.md for usage and CONTRACT.md for the template/recipe layout.
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEMPLATES_DIR="${POC_TEMPLATES_DIR:-$SKILL_DIR/templates}"
RECIPES_DIR="${POC_RECIPES_DIR:-$SKILL_DIR/recipes}"
POC_HOME="${POC_HOME:-$HOME/dev/projects/poc}"
POC_ID_PREFIX="${POC_ID_PREFIX:-dev.poc}"
ANDROID_HOME="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/dev/androiddev/sdk}}"
STUDIO_ROOT="${POC_STUDIO_ROOT:-$HOME/dev/androiddev}"
ATLANTIC_CLI="${POC_ATLANTIC_CLI:-$(realpath -m "$SKILL_DIR/../../cloud/atlanticnet/atlantic_server.py")}"
WIN_TARGET="x86_64-pc-windows-msvc"

# ----- helpers -----

die() {
	echo "poc: $*" >&2
	exit 1
}

info() {
	echo "poc: $*"
}

have() {
	command -v "$1" >/dev/null 2>&1
}

# Print and run a command.
run() {
	echo "+ $*"
	"$@"
}

# Escape a string for use as a sed replacement with | as delimiter.
sed_escape() {
	printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'
}

# Title-case a kebab slug: my-app -> My App.
title_case() {
	local out="" part
	local IFS='-'
	for part in $1; do
		[[ -z "$part" ]] && continue
		out+="${out:+ }${part^}"
	done
	printf '%s' "$out"
}

# Detect project type of a dir: tauri | android | unknown.
project_type() {
	local dir="$1"
	if [[ -f "$dir/src-tauri/tauri.conf.json" || -f "$dir/src-tauri/Cargo.toml" ]]; then
		echo tauri
	elif [[ -f "$dir/settings.gradle.kts" || -f "$dir/settings.gradle" || -f "$dir/gradlew" ]]; then
		echo android
	else
		echo unknown
	fi
}

# Newest Android Studio bundled JBR, or empty.
studio_jbr() {
	local d
	d="$(find "$STUDIO_ROOT" -maxdepth 2 -type d -path "$STUDIO_ROOT/android-studio-*/jbr" 2>/dev/null | sort -V | tail -n1)"
	[[ -n "$d" && -x "$d/bin/java" ]] && echo "$d"
	return 0
}

# Java home to use for Gradle: POC_JAVA_HOME, else Studio JBR.
android_java_home() {
	if [[ -n "${POC_JAVA_HOME:-}" ]]; then
		echo "$POC_JAVA_HOME"
	else
		studio_jbr
	fi
}

adb_bin() {
	echo "$ANDROID_HOME/platform-tools/adb"
}

# List AVD names from ~/.android/avd/*.ini.
list_avds() {
	local avd_dir="${ANDROID_AVD_HOME:-$HOME/.android/avd}" f
	for f in "$avd_dir"/*.ini; do
		[[ -e "$f" ]] || continue
		basename "$f" .ini
	done
}

# ----- check -----

CHECK_FAIL=0

row() {
	# row <status> <name> <detail>
	printf '  %-8s %-30s %s\n' "$1" "$2" "${3:-}"
}

ok() {
	row ok "$1" "${2:-}"
}

miss() {
	row missing "$1" "${2:-}"
	CHECK_FAIL=1
}

warn() {
	row warn "$1" "${2:-}"
}

check_core() {
	local v major
	if have rustc && have cargo; then
		ok rustc/cargo "$(rustc --version | awk '{print $2}')"
	else
		miss rustc/cargo "install via https://rustup.rs"
	fi
	if have node; then
		v="$(node --version)"
		major="${v#v}"
		major="${major%%.*}"
		if (( major >= 20 )); then
			ok node "$v"
		else
			miss node "$v, need >= 20"
		fi
	else
		miss node "need >= 20"
	fi
	if have npm; then
		ok npm "$(npm --version)"
	else
		miss npm
	fi
}

check_linux() {
	echo "Linux (Tauri)"
	check_core
	local dnf_missing=() apt_missing=() mod
	if ! have pkg-config; then
		miss pkg-config
		dnf_missing+=(pkgconf-pkg-config)
		apt_missing+=(pkg-config)
	fi
	# module|fedora pkg|ubuntu pkg
	local mods=(
		"webkit2gtk-4.1|webkit2gtk4.1-devel|libwebkit2gtk-4.1-dev"
		"javascriptcoregtk-4.1|javascriptcoregtk4.1-devel|libjavascriptcoregtk-4.1-dev"
		"libsoup-3.0|libsoup3-devel|libsoup-3.0-dev"
		"librsvg-2.0|librsvg2-devel|librsvg2-dev"
		"openssl|openssl-devel|libssl-dev"
	)
	local entry name fpkg upkg
	for entry in "${mods[@]}"; do
		IFS='|' read -r name fpkg upkg <<<"$entry"
		if have pkg-config && pkg-config --exists "$name"; then
			ok "$name" "$(pkg-config --modversion "$name")"
		else
			miss "$name"
			dnf_missing+=("$fpkg")
			apt_missing+=("$upkg")
		fi
	done
	if have pkg-config && pkg-config --exists ayatana-appindicator3-0.1; then
		ok appindicator "ayatana-appindicator3-0.1 $(pkg-config --modversion ayatana-appindicator3-0.1)"
	elif have pkg-config && pkg-config --exists appindicator3-0.1; then
		ok appindicator "appindicator3-0.1 $(pkg-config --modversion appindicator3-0.1)"
	else
		miss appindicator "ayatana-appindicator3-0.1 or appindicator3-0.1"
		dnf_missing+=(libappindicator-gtk3-devel)
		apt_missing+=(libayatana-appindicator3-dev)
	fi
	local tool
	for tool in gcc curl wget file; do
		if have "$tool"; then
			ok "$tool"
		else
			miss "$tool"
			dnf_missing+=("$tool")
			[[ "$tool" == gcc ]] && apt_missing+=(build-essential) || apt_missing+=("$tool")
		fi
	done
	if (( ${#dnf_missing[@]} )); then
		echo
		echo "  Fedora:  sudo dnf install ${dnf_missing[*]}"
		echo "  Ubuntu:  sudo apt install ${apt_missing[*]} libxdo-dev"
	fi
}

check_android() {
	echo "Android ($ANDROID_HOME)"
	if [[ -d "$ANDROID_HOME" ]]; then
		ok ANDROID_HOME "$ANDROID_HOME"
	else
		miss ANDROID_HOME "$ANDROID_HOME not found; set ANDROID_HOME"
		return 0
	fi
	if [[ -x "$(adb_bin)" ]]; then
		ok adb "$("$(adb_bin)" version 2>/dev/null | head -n1 | awk '{print $NF}')"
	else
		miss adb "install platform-tools via Studio SDK Manager"
	fi
	if [[ -x "$ANDROID_HOME/emulator/emulator" ]]; then
		ok emulator "$ANDROID_HOME/emulator/emulator"
	else
		warn emulator "needed only for poc.sh emu"
	fi
	local sdkm=""
	sdkm="$(ls -d "$ANDROID_HOME"/cmdline-tools/*/bin/sdkmanager 2>/dev/null | sort -V | tail -n1 || true)"
	if [[ -n "$sdkm" ]]; then
		ok sdkmanager "$sdkm"
	elif [[ -x "$ANDROID_HOME/tools/bin/sdkmanager" ]]; then
		warn sdkmanager "legacy tools/bin only; install cmdline-tools from Studio for CLI use"
	else
		warn sdkmanager "none; use Studio SDK Manager"
	fi
	local plats
	plats="$(ls "$ANDROID_HOME/platforms" 2>/dev/null | sort -V | tr '\n' ' ' || true)"
	if [[ -n "$plats" ]]; then
		ok platforms "$plats"
	else
		miss platforms "install an SDK platform via Studio"
	fi
	local bt
	bt="$(ls "$ANDROID_HOME/build-tools" 2>/dev/null | grep -E '^[0-9]' | sort -V | tail -n1 || true)"
	if [[ -n "$bt" ]]; then
		ok build-tools "newest $bt"
	else
		miss build-tools
	fi
	local avds
	avds="$(list_avds | tr '\n' ' ')"
	if [[ -n "$avds" ]]; then
		ok AVDs "$avds"
	else
		warn AVDs "none; create one in Studio Device Manager"
	fi
	local imgs
	imgs="$(cd "$ANDROID_HOME/system-images" 2>/dev/null && ls -d */*/* 2>/dev/null | sort -V | tr '\n' ' ' || true)"
	if [[ -n "$imgs" ]]; then
		ok system-images "$imgs"
	else
		warn system-images "none"
	fi
	local ndk
	ndk="$(ls "$ANDROID_HOME/ndk" 2>/dev/null | sort -V | tail -n1 || true)"
	if [[ -n "$ndk" ]]; then
		ok NDK "$ndk (only needed for Tauri Android)"
	elif [[ -d "$ANDROID_HOME/ndk-bundle" ]]; then
		ok NDK "ndk-bundle (only needed for Tauri Android)"
	else
		warn NDK "absent; only needed for Tauri Android, not Compose"
	fi
	local jh sysv
	jh="$(android_java_home)"
	if [[ -n "$jh" ]]; then
		ok JDK "JAVA_HOME=$jh ($("$jh/bin/java" -version 2>&1 | head -n1))"
	else
		miss JDK "no Studio JBR under $STUDIO_ROOT/android-studio-*/jbr; set POC_JAVA_HOME"
	fi
	if have java; then
		sysv="$(java -version 2>&1 | head -n1)"
		row info "system java" "$sysv (AGP may reject new majors; poc.sh uses the JBR)"
	fi
}

check_windows() {
	echo "Windows (cross-build from Linux, or GitHub Actions)"
	check_core
	local local_ok=1
	if have rustup && rustup target list --installed 2>/dev/null | grep -qx "$WIN_TARGET"; then
		ok "target $WIN_TARGET"
	else
		warn "target $WIN_TARGET" "rustup target add $WIN_TARGET"
		local_ok=0
	fi
	if have cargo-xwin; then
		ok cargo-xwin "$(cargo-xwin --version 2>/dev/null | head -n1)"
	else
		warn cargo-xwin "cargo install --locked cargo-xwin"
		local_ok=0
	fi
	if have makensis; then
		ok nsis "$(makensis -VERSION 2>/dev/null)"
	else
		warn nsis "Fedora: mingw32-nsis, Ubuntu: nsis"
		local_ok=0
	fi
	if have lld || have ld.lld || have lld-link; then
		ok lld
	else
		warn lld "Fedora/Ubuntu: lld"
		local_ok=0
	fi
	if have llvm-rc; then
		ok llvm-rc
	else
		warn llvm-rc "Fedora/Ubuntu: llvm"
		local_ok=0
	fi
	local gh_ok=0
	if have gh && gh auth status >/dev/null 2>&1; then
		ok "gh auth" "GitHub Actions route available"
		gh_ok=1
	elif have gh; then
		warn "gh auth" "run: gh auth login"
	else
		warn gh "install GitHub CLI for the Actions route"
	fi
	if (( local_ok )); then
		row route "local cross-build" "ready"
	else
		row route "local cross-build" "not ready (see warn lines)"
	fi
	if (( gh_ok )); then
		row route "GitHub Actions" "ready"
	else
		row route "GitHub Actions" "not ready"
	fi
	if (( ! local_ok && ! gh_ok )); then
		echo "  no Windows build route is ready"
		CHECK_FAIL=1
	fi
}

cmd_check() {
	local do_linux=0 do_android=0 do_windows=0
	while (( $# )); do
		case "$1" in
			--linux) do_linux=1 ;;
			--android) do_android=1 ;;
			--windows) do_windows=1 ;;
			--all) do_linux=1; do_android=1; do_windows=1 ;;
			*) die "check: unknown option $1" ;;
		esac
		shift
	done
	(( do_linux + do_android + do_windows )) || do_linux=1
	(( do_linux )) && { check_linux; echo; }
	(( do_android )) && { check_android; echo; }
	(( do_windows )) && { check_windows; echo; }
	if (( CHECK_FAIL )); then
		echo "result: missing requirements (report only, nothing installed)"
		return 1
	fi
	echo "result: ok"
}

# ----- new -----

# Insert recipe cargo deps after the `# recipe-deps` marker.
insert_cargo_deps() {
	local cargo="$1" deps="$2"
	[[ -f "$cargo" ]] || die "recipe has cargo-deps.toml but $cargo is missing"
	grep -q '^[[:space:]]*# recipe-deps' "$cargo" || die "no '# recipe-deps' marker in $cargo"
	awk -v depfile="$deps" '
		{ print }
		/^[[:space:]]*# recipe-deps/ && !done {
			while ((getline line < depfile) > 0) print line
			done = 1
		}
	' "$cargo" >"$cargo.tmp"
	mv "$cargo.tmp" "$cargo"
}

# Merge recipe npm deps into package.json.
merge_npm_deps() {
	local pkg="$1" deps="$2"
	[[ -f "$pkg" ]] || die "recipe has npm-deps.json but $pkg is missing"
	have node || die "node is required to merge npm-deps.json"
	node - "$pkg" "$deps" <<'EOF'
const fs = require("fs");
const [pkgPath, depsPath] = process.argv.slice(2);
const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf8"));
const extra = JSON.parse(fs.readFileSync(depsPath, "utf8"));
for (const [key, val] of Object.entries(extra)) {
    if (val && typeof val === "object" && !Array.isArray(val)) {
        pkg[key] = Object.assign({}, pkg[key] || {}, val);
    } else {
        pkg[key] = val;
    }
}
fs.writeFileSync(pkgPath, JSON.stringify(pkg, null, 4) + "\n");
EOF
}

# Replace placeholders in all text files under a dir.
substitute_text() {
	local dir="$1" f
	local s_slug s_name s_id s_pkg s_rust
	s_slug="$(sed_escape "$APP_SLUG")"
	s_name="$(sed_escape "$APP_NAME")"
	s_id="$(sed_escape "$APP_ID")"
	s_pkg="$(sed_escape "$APP_PKG_DIR")"
	s_rust="$(sed_escape "$APP_RUST")"
	while IFS= read -r -d '' f; do
		sed -i \
			-e "s|__APP_SLUG__|$s_slug|g" \
			-e "s|__APP_NAME__|$s_name|g" \
			-e "s|__APP_ID__|$s_id|g" \
			-e "s|__APP_PKG_DIR__|$s_pkg|g" \
			-e "s|__APP_RUST__|$s_rust|g" \
			"$f"
	done < <(grep -rIlZ -e '__APP_SLUG__' -e '__APP_NAME__' -e '__APP_ID__' -e '__APP_PKG_DIR__' -e '__APP_RUST__' "$dir" || true)
}

# Expand placeholders in a single name.
expand_name() {
	local s="$1"
	s="${s//__APP_SLUG__/$APP_SLUG}"
	s="${s//__APP_NAME__/$APP_NAME}"
	s="${s//__APP_ID__/$APP_ID}"
	s="${s//__APP_PKG_DIR__/$APP_PKG_DIR}"
	s="${s//__APP_RUST__/$APP_RUST}"
	printf '%s' "$s"
}

# Rename paths containing placeholders, deepest first.
substitute_paths() {
	local dir="$1" p parent base newbase target
	while IFS= read -r -d '' p; do
		parent="$(dirname "$p")"
		base="$(basename "$p")"
		newbase="$(expand_name "$base")"
		target="$parent/$newbase"
		mkdir -p "$(dirname "$target")"
		if [[ -d "$p" && -d "$target" ]]; then
			cp -a "$p/." "$target/"
			rm -rf "$p"
		else
			mv "$p" "$target"
		fi
	done < <(find "$dir" -depth -name '*__APP_*__*' -print0)
}

cmd_new() {
	local slug="" template="" recipe="" title="" force=0
	while (( $# )); do
		case "$1" in
			--template) template="${2:?--template needs a value}"; shift ;;
			--recipe) recipe="${2:?--recipe needs a value}"; shift ;;
			--title) title="${2:?--title needs a value}"; shift ;;
			--force) force=1 ;;
			-*) die "new: unknown option $1" ;;
			*) [[ -z "$slug" ]] || die "new: extra argument $1"; slug="$1" ;;
		esac
		shift
	done
	[[ -n "$slug" ]] || die "usage: poc.sh new <slug> [--template T] [--recipe R] [--title T] [--force]"
	[[ "$slug" =~ ^[a-z][a-z0-9-]*$ ]] || die "slug must match ^[a-z][a-z0-9-]*\$: $slug"
	[[ "$slug" != *- ]] || die "slug must not end with a hyphen: $slug"
	# Title lands in JSON, HTML, Android XML and bundle file names, so keep it plain.
	if [[ -n "$title" && ! "$title" =~ ^[A-Za-z0-9][A-Za-z0-9\ ._+()-]{0,39}$ ]]; then
		die "--title: up to 40 letters, digits, spaces and . _ + ( ) -, starting with a letter or digit"
	fi

	local rdir=""
	if [[ -n "$recipe" ]]; then
		rdir="$RECIPES_DIR/$recipe"
		[[ -d "$rdir" ]] || die "recipe not found: $rdir"
		[[ -f "$rdir/template" ]] || die "recipe $recipe has no template file"
		local rtemplate
		rtemplate="$(head -n1 "$rdir/template" | tr -d '[:space:]')"
		if [[ -n "$template" && "$template" != "$rtemplate" ]]; then
			die "recipe $recipe needs template $rtemplate, not $template"
		fi
		template="$rtemplate"
	fi
	template="${template:-tauri-tray}"
	local tdir="$TEMPLATES_DIR/$template"
	[[ -d "$tdir" ]] || die "template not found: $tdir"

	APP_SLUG="$slug"
	APP_NAME="${title:-$(title_case "$slug")}"
	APP_ID="$POC_ID_PREFIX.${slug//-/}"
	APP_PKG_DIR="${APP_ID//.//}"
	APP_RUST="${slug//-/_}"

	local dest="$POC_HOME/$slug"
	if [[ -e "$dest" ]]; then
		(( force )) || die "$dest exists; pass --force to replace it (old copy is kept as a backup)"
	fi

	mkdir -p "$POC_HOME"
	local stage
	stage="$(mktemp -d "$POC_HOME/.poc-new-$slug.XXXXXX")"
	trap 'rm -rf "$stage"' EXIT

	cp -a "$tdir/." "$stage/"
	if [[ -n "$rdir" ]]; then
		[[ -d "$rdir/overlay" ]] && cp -a "$rdir/overlay/." "$stage/"
		[[ -f "$rdir/cargo-deps.toml" ]] && insert_cargo_deps "$stage/src-tauri/Cargo.toml" "$rdir/cargo-deps.toml"
		[[ -f "$rdir/npm-deps.json" ]] && merge_npm_deps "$stage/package.json" "$rdir/npm-deps.json"
	fi
	substitute_text "$stage"
	substitute_paths "$stage"
	[[ -f "$stage/gradlew" ]] && chmod +x "$stage/gradlew"

	if [[ -e "$dest" ]]; then
		local bak
		bak="$dest.bak-$(date +%Y%m%d%H%M%S)"
		mv "$dest" "$bak"
		info "moved existing project to $bak"
	fi
	mv "$stage" "$dest"
	trap - EXIT

	if have git && git config user.name >/dev/null && git config user.email >/dev/null; then
		(
			cd "$dest"
			git init -q
			git add -A
			git commit -q -m "Initial $template scaffold${recipe:+ with $recipe recipe}"
		)
		info "git repo initialized with an initial commit (not pushed)"
	else
		info "skipped git init: git user.name and user.email must both be set (git config --global user.name ...)"
	fi

	echo
	echo "Created $APP_NAME ($APP_ID) at $dest"
	echo "  template: $template${recipe:+, recipe: $recipe}"
	echo
	echo "Next steps:"
	case "$(project_type "$dest")" in
		tauri)
			echo "  $0 check"
			echo "  $0 dev $dest"
			echo "  $0 build linux $dest"
			echo "  $0 build windows $dest"
			;;
		android)
			echo "  $0 check --android"
			echo "  open $dest in Android Studio, or: $0 build android $dest"
			echo "  $0 emu --dir $dest   (preview; add --yes after the user confirms)"
			;;
		*)
			echo "  cd $dest"
			;;
	esac
}

# ----- dev / build -----

npm_install_if_needed() {
	local dir="$1"
	if [[ ! -d "$dir/node_modules" ]]; then
		(cd "$dir" && run npm install)
	fi
}

cmd_dev() {
	local dir="${1:-.}"
	[[ -d "$dir" ]] || die "no such dir: $dir"
	case "$(project_type "$dir")" in
		tauri)
			npm_install_if_needed "$dir"
			cd "$dir"
			run npx tauri dev
			;;
		android)
			echo "Android project: open $dir in Android Studio ($STUDIO_ROOT/android-studio-*/bin/studio.sh)"
			echo "or build from the CLI: $0 build android $dir"
			;;
		*)
			die "$dir is not a tauri-tray or android-compose project"
			;;
	esac
}

windows_local_ready() {
	have cargo-xwin && have makensis && have rustup \
		&& rustup target list --installed 2>/dev/null | grep -qx "$WIN_TARGET"
}

build_windows_gh_hint() {
	local dir="$1" slug
	slug="$(basename "$(cd "$dir" && pwd)")"
	cat <<EOF
Local cross-build tools are missing (need cargo-xwin, nsis/makensis and rustup target $WIN_TARGET).
See: $0 check --windows

GitHub Actions route: the template ships .github/workflows/windows.yml.
Run these yourself (poc.sh does not push or create repos):

  cd $dir
  gh repo create $slug --private --source . --push
  gh workflow run windows.yml
  gh run watch
  gh run download --dir dist-windows

The NSIS installer lands under dist-windows/.
EOF
}

cmd_build() {
	local target="${1:-}" dir="${2:-.}"
	[[ -n "$target" ]] || die "usage: poc.sh build linux|windows|android [dir]"
	[[ -d "$dir" ]] || die "no such dir: $dir"
	local ptype
	ptype="$(project_type "$dir")"
	case "$target" in
		linux)
			[[ "$ptype" == tauri ]] || die "build linux needs a tauri-tray project"
			npm_install_if_needed "$dir"
			(cd "$dir" && run npx tauri build)
			echo "bundles: $dir/src-tauri/target/release/bundle/"
			;;
		windows)
			[[ "$ptype" == tauri ]] || die "build windows needs a tauri-tray project"
			if windows_local_ready; then
				npm_install_if_needed "$dir"
				(cd "$dir" && run npx tauri build --runner cargo-xwin --target "$WIN_TARGET" --bundles nsis)
				echo "installer: $dir/src-tauri/target/$WIN_TARGET/release/bundle/nsis/"
			else
				build_windows_gh_hint "$dir"
			fi
			;;
		android)
			[[ "$ptype" == android ]] || die "build android needs an android-compose project"
			local jh
			jh="$(android_java_home)"
			[[ -n "$jh" ]] || die "no Studio JBR found; set POC_JAVA_HOME (see: $0 check --android)"
			[[ -x "$dir/gradlew" ]] || die "$dir/gradlew missing; open the project once in Android Studio or run 'gradle wrapper' there"
			(
				cd "$dir"
				export JAVA_HOME="$jh" ANDROID_HOME
				echo "JAVA_HOME=$JAVA_HOME ANDROID_HOME=$ANDROID_HOME"
				run ./gradlew assembleDebug
			)
			local apk
			apk="$(find_apk "$dir")"
			[[ -n "$apk" ]] && echo "apk: $apk" || echo "apk: not found under $dir/app/build/outputs/apk/debug"
			;;
		*)
			die "unknown build target: $target"
			;;
	esac
}

# ----- emu -----

find_apk() {
	local dir="$1"
	ls -t "$dir"/app/build/outputs/apk/debug/*.apk 2>/dev/null | head -n1 || true
}

# applicationId from the APK via aapt/aapt2, else from Gradle files.
apk_app_id() {
	local apk="$1" dir="$2" bt tool id=""
	bt="$(ls -d "$ANDROID_HOME"/build-tools/[0-9]* 2>/dev/null | sort -V | tail -n1 || true)"
	if [[ -n "$apk" && -f "$apk" && -n "$bt" ]]; then
		for tool in aapt2 aapt; do
			if [[ -x "$bt/$tool" ]]; then
				id="$("$bt/$tool" dump badging "$apk" 2>/dev/null | sed -n "s/^package: name='\([^']*\)'.*/\1/p" | head -n1)"
				[[ -n "$id" ]] && break
			fi
		done
	fi
	if [[ -z "$id" ]]; then
		id="$(grep -hoE 'applicationId[[:space:]]*=?[[:space:]]*"[^"]+"' "$dir"/app/build.gradle* 2>/dev/null | head -n1 | sed -E 's/.*"([^"]+)"/\1/' || true)"
	fi
	printf '%s' "$id"
}

cmd_emu() {
	local avd="" apk="" dir="." app_id="" yes=0
	while (( $# )); do
		case "$1" in
			--avd) avd="${2:?}"; shift ;;
			--apk) apk="${2:?}"; shift ;;
			--dir) dir="${2:?}"; shift ;;
			--app-id) app_id="${2:?}"; shift ;;
			--yes) yes=1 ;;
			*) die "emu: unknown option $1" ;;
		esac
		shift
	done
	[[ -n "$avd" ]] || avd="$(list_avds | tail -n1)"
	[[ -n "$apk" ]] || apk="$(find_apk "$dir")"
	[[ -n "$app_id" ]] || app_id="$(apk_app_id "$apk" "$dir")"
	local adb emu
	adb="$(adb_bin)"
	emu="$ANDROID_HOME/emulator/emulator"

	echo "Emulator plan:"
	echo "  AVD:     ${avd:-(none found; create one in Studio Device Manager)}"
	echo "  APK:     ${apk:-(none found; run: $0 build android $dir)}"
	echo "  app id:  ${app_id:-(unknown; pass --app-id)}"
	echo "  steps:   start emulator, adb wait-for-device, wait for boot, adb install -r, launch via monkey"
	if (( ! yes )); then
		echo
		echo "Not started. The user must confirm, then rerun with --yes."
		exit 2
	fi

	[[ -n "$avd" ]] || die "no AVD"
	[[ -n "$apk" && -f "$apk" ]] || die "no APK"
	[[ -x "$emu" ]] || die "emulator not found at $emu"
	[[ -x "$adb" ]] || die "adb not found at $adb"

	if "$adb" devices | grep -q '^emulator-.*device$'; then
		info "an emulator is already running; reusing it"
	else
		local log="${TMPDIR:-/tmp}/poc-emu-$avd.log"
		info "starting $avd (log: $log)"
		nohup "$emu" -avd "$avd" >"$log" 2>&1 &
	fi
	run "$adb" wait-for-device
	local i
	for (( i = 0; i < 150; i++ )); do
		[[ "$("$adb" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]] && break
		sleep 2
	done
	(( i < 150 )) || die "emulator did not finish booting in 300s"
	run "$adb" install -r "$apk"
	if [[ -n "$app_id" ]]; then
		run "$adb" shell monkey -p "$app_id" -c android.intent.category.LAUNCHER 1
	else
		info "installed; app id unknown so not launched"
	fi
}

# ----- windows-vm -----

cmd_windows_vm() {
	local yes=0 name="poc-win" plan="G2.4GB" location="USEAST1" image="" ttl="2h"
	local extra=()
	while (( $# )); do
		case "$1" in
			--yes) yes=1 ;;
			--name) name="${2:?}"; shift ;;
			--plan) plan="${2:?}"; shift ;;
			--location) location="${2:?}"; shift ;;
			--image) image="${2:?}"; shift ;;
			--ttl) ttl="${2:?}"; shift ;;
			--preset|--bootstrap) die "windows-vm: $1 is not supported (bootstrap is bash over SSH)" ;;
			*) extra+=("$1") ;;
		esac
		shift
	done
	[[ -n "$image" ]] || die "windows-vm: --image is required (Windows imageid from the Atlantic portal; there is no public list)"
	local cmd=("$ATLANTIC_CLI" create --name "$name" --plan "$plan" --location "$location" --image "$image" --ttl "$ttl" "${extra[@]}")
	echo "Atlantic.net command:"
	echo "  ${cmd[*]}"
	if (( ! yes )); then
		echo
		echo "Not created. The user must confirm, then rerun with --yes."
		exit 2
	fi
	[[ -x "$ATLANTIC_CLI" ]] || die "atlanticnet CLI not found at $ATLANTIC_CLI"
	"${cmd[@]}"
	cat <<EOF

RDP next steps:
  - connect: xfreerdp /v:<IP> /u:Administrator /dynamic-resolution
    (Remmina also works). The password is in the Atlantic portal or welcome email.
  - copy the installer over: xfreerdp ... /drive:share,<project>/src-tauri/target/$WIN_TARGET/release/bundle/nsis
  - when done: $ATLANTIC_CLI destroy <instanceid> --yes
    or $ATLANTIC_CLI reap after the $ttl TTL.
EOF
}

# ----- help -----

cmd_help() {
	cat <<EOF
poc.sh: scaffold, check, build and test small POC apps

Usage:
  poc.sh new <slug> [--template tauri-tray|android-compose] [--recipe NAME] [--title "My App"] [--force]
  poc.sh check [--linux] [--android] [--windows] [--all]     report only, never installs (default: --linux)
  poc.sh dev [dir]                                          tauri: npm install + npx tauri dev
  poc.sh build linux|windows|android [dir]
  poc.sh emu [--avd NAME] [--apk PATH] [--dir DIR] [--app-id ID] [--yes]
  poc.sh windows-vm --image ID [--plan P] [--location L] [--name N] [--ttl 2h] [--yes] [atlantic args...]
  poc.sh help

emu and windows-vm print their plan and exit 2 unless --yes is given.

Environment:
  POC_HOME            project root (default: \$HOME/dev/projects/poc)
  POC_ID_PREFIX       app id prefix (default: dev.poc)
  POC_TEMPLATES_DIR   templates dir (default: skill templates/)
  POC_RECIPES_DIR     recipes dir (default: skill recipes/)
  ANDROID_HOME        Android SDK (default: \$HOME/dev/androiddev/sdk)
  POC_STUDIO_ROOT     dir holding android-studio-*/ (default: \$HOME/dev/androiddev)
  POC_JAVA_HOME       JDK for Gradle (default: newest Studio JBR)
EOF
}

main() {
	local sub="${1:-help}"
	(( $# )) && shift
	case "$sub" in
		new) cmd_new "$@" ;;
		check) cmd_check "$@" ;;
		dev) cmd_dev "$@" ;;
		build) cmd_build "$@" ;;
		emu) cmd_emu "$@" ;;
		windows-vm) cmd_windows_vm "$@" ;;
		help|-h|--help) cmd_help ;;
		*) cmd_help >&2; exit 1 ;;
	esac
}

main "$@"
