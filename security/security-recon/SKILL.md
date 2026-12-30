---
name: security-recon
description: Read-only "Security Concern Recon" of one or more servers over key-based SSH, with drop-in vulnerability profiles for version rules, patch tells and IOCs. Checks OS, PHP packages and SAPIs, listening ports, suspicious processes, recently changed PHP files and webshell patterns, new cron jobs and timers, pending security updates and auth activity, then prints a one-line verdict per host. Use when a new CVE drops and you need a fleet patch check, when a compromise is suspected, or for a quick posture sweep.
---

# Security recon

A fast, read-only sweep that says per host whether it is `clean`, `needs patch`, `suspicious` or `unknown/no access`, with a report behind each verdict. It never changes the target.

## Usage

```bash
SKILL_DIR=<directory containing this SKILL.md>
"$SKILL_DIR/recon.sh" -p php-2026-10 web01.example.com web02.example.com
"$SKILL_DIR/recon.sh" -p php-2026-10,httpd-2026-11 web01.example.com   # PHP and httpd together
"$SKILL_DIR/recon.sh" -d 3 deploy@web03.example.com        # no profile, 3-day window
"$SKILL_DIR/recon.sh" -m /mnt/web01-root web01.example.com # file checks on a mount
```

- `-o`: output dir for reports, default `tmp/security-recon` in this repo or `./security-recon`
- `-p`: profile name in `profiles/` or a path to a `.conf`; comma separate to combine a PHP and an httpd profile
- `-d`: lookback window in days for file, cron and auth checks, default 7
- `-m`: run file-only checks against a mounted remote root instead of SSH

Reports land in `./tmp/security-recon/<host>/report.txt` inside this repo, else `./security-recon/<host>/report.txt`. Each host prints `<host>: <verdict>  upload_progress=off|on?  (<report>)`. `on?` means no Off setting was found in any config; check the SAPI by hand. Read the report before acting on a verdict, and quote the matching lines when reporting to the user.

## Access

- **Key-based SSH:** runs with `BatchMode=yes`, `PasswordAuthentication=no` and `StrictHostKeyChecking=yes`. An unknown host key fails as `unknown/no access`; the user adds it, not the script.
- **Existing ControlMaster or ssh-agent:** picked up automatically from `~/.ssh/config` and `SSH_AUTH_SOCK`.
- **Mounted filesystem:** gvfs or sshfs, via `-m`. Only file checks run; process, port and package checks need SSH.
- One SSH session per host. sudo only as `sudo -n`; without it the report says `sudo: no` and some sections come back partial.

## Checks

| Section | What it tells you |
|---------|-------------------|
| os | Distro and release, which decides the package source |
| php packages | `rpm -qa 'php*'`, enabled `dnf module` stream, or `dpkg-query` |
| php version | `PHP_VERSION` of the CLI binary, compared against the profile |
| patch tell | Profile's tell command, informational unless trusted |
| php changelog | Top of `rpm -q --changelog` for each `*php-common` (base and Remi SCL). `CLVER` is the real packaged version, and `CHANGELOG_CVE` means the profile's CVE ids appear, proving a backport even when the version wasn't bumped |
| ini mitigations | `INI_CLI` from `php -i`, plus `INI_CONF` lines from php.ini, php.d, fpm pools and httpd confs, since the SAPIs can differ from the CLI: `session.upload_progress.enabled`, `upload_max_filesize`, `post_max_size`, `memory_limit` |
| sapis | php-fpm, php-cgi, httpd/apache2 with mod_php, LiteSpeed, FrankenPHP |
| web stack | `HTTPD_V` from `httpd -v`, plus `STACKPKG`, the changelog top line `STACKCL` and `STACK_CVE` profile id hits for httpd, mod_http2 and libnghttp2, or the Debian apache2 and libnghttp2-14 packages. These ship and get fixed separately: on EL9 and later mod_http2 is its own RPM with its own version, so the httpd version alone says nothing about it. Pending updates for them show as `STACKUPD` |
| httpd http2 | `H2_MODULE`, `H2_PROTOCOLS` and `H2=on|off`: mod_http2 loaded and h2/h2c in `Protocols`, the exposure precondition for mod_http2 CVEs. Informational, not part of the verdict |
| listening | `ss -tulpn`, to spot unexpected listeners |
| suspicious processes | `WEBCHILD`: shell, curl/wget, nc, base64, perl or python under a web/PHP parent. `IOC`: profile regex hit. `TMPEXEC`/`EXE`: running from /tmp, /dev/shm or /var/tmp. `EXEDEL`: a deleted binary elsewhere, usually an update; adds `+review` to the verdict instead of `suspicious` |
| recent php files | PHP files in web roots changed within the window, max 200 |
| webshell patterns | `eval(base64_decode(`, `system($_POST`, `assert($_GET`, `/e` regex and similar, max 50 |
| cron and timers | `NEWCRON`/`NEWTIMER`: files changed within the window |
| pending security updates | `dnf updateinfo --security` and `PHPUPD` lines from the cache (`-C`, no metadata refresh) |
| auth | `lastb`, `last` and sshd Failed/Accepted from the journal |

Verdict order: any `WEBCHILD`, `IOC`, `TMPEXEC`, `EXE` or `WEBSHELL` line is `suspicious`. A changelog naming the profile's CVEs is patched. Otherwise the lowest `CLVER` across installed streams, or `PHP_VERSION` without RPMs, is checked: a version below the profile's fixed release, an EOL branch, or a pending PHP update is `needs patch`. Distro RPMs backport fixes without bumping upstream versions, so on RHEL family hosts confirm a `needs patch` against the vendor errata before escalating. Recent PHP files alone don't change the verdict; review them.

The output line also carries `stack=`, separate from the PHP verdict:

- `clean`: every `STACK_CVES` id appears in a stack changelog, or `httpd -v` is at or past `STACK_HTTPD_FIXED`.
- `open(<ids>)`: the listed ids appear in no changelog, so check the vendor errata. With `h2=off` the mod_http2 ids aren't reachable.
- `+upd`: httpd, mod_http2 or libnghttp2 updates are pending.
- `n/a`: no httpd. Without an httpd profile it shows only `upd` or `-`.

## Node.js check

`node-recon.sh [-p node-2026-10] [-P /var/www/hosted]... host...` finds Node projects and judges only the ones that run as services. It never runs npm, pnpm, yarn or pm2.

- **Projects:** `package.json` up to 3 levels under each `-P` path (default `/var/www/hosted`), plus the working directory of every running node, npm, pnpm or yarn process.
- **Service or build:** a project is a `SERVICE` if a process runs from it, a systemd unit's `WorkingDirectory` points at it, or it has a pm2 `ecosystem.config.*`. It's `maybe` if `scripts` has a name outside the build/dev list in the profile (`NODE_BUILD_SCRIPTS`), and `build` otherwise.
- **Which node:**
  1. the running process's binary
  2. `.nvmrc`, `.node-version` or `.tool-versions`
  3. the owner's nvm default (the home dir must be readable, so run as root or the owner for `svc-*` accounts)
  4. system node
- **Stale processes:** a process whose binary was replaced, or one started before the system node binary's mtime, gets `restart needed`. The fix isn't live until the process restarts.
- **Brotli:** distro node, as on EL, can link the system `libbrotli`. The report says `links system libbrotli` and judges that package against `BROTLI_FIXED`. NodeSource and official builds bundle Brotli, so they follow the node version.
- **Reports:** `<user>_<host>/node-report.txt`.

## Adding a profile

Drop `profiles/<name>.conf` (sourced by bash) and an optional `profiles/<name>.md` with sources and context. Variables:

- `PROFILE_NAME`: short id
- `PROFILE_CVES`: regex of CVE ids to find in package changelogs
- `PROFILE_FIXED`: space-separated fixed versions, one per branch (`8.4.27`)
- `PROFILE_EOL`: branch prefixes with no upstream fix (`8.1 7`)
- `PROFILE_TELL_CMD`: remote command whose output shows the fix; `PROFILE_TELL_TRUSTED=1` only when a source confirms it
- `PROFILE_PROC_IOC`: extended regex matched against `ps` lines
- `PROFILE_PARENTS`: regex of parent process names whose shell children count as suspicious
- `STACK_CVES`: space-separated CVE ids to find in the httpd, mod_http2 and libnghttp2 changelogs
- `STACK_HTTPD_FIXED`: upstream httpd release that fixes every `STACK_CVES` id
- `STACK_PKGS`: overrides the inventoried package list

Copy IOCs exactly as the sources give them, cite the sources in the `.md`, and mark anything unconfirmed.

## Safety

- Read-only: nothing is written on the target. No restarts, no package installs, no `dnf makecache`.
- No exploitation or probing of the vulnerability itself.
- Never prompt for, accept or store passwords, and never copy keys anywhere.
- Only scan hosts the user owns or is authorized to assess.
- Reports may hold usernames, IPs and paths; keep them in `tmp/`, which stays out of commits.
