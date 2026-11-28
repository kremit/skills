---
name: acme-cert
description: Use when the user wants a TLS certificate from Let's Encrypt or another ACME CA set up end to end with acme.sh, by DNS-01, including wildcard and SAN certs, a DNS host without an API (CNAME alias to a zone that has one), installing acme.sh, DNS provider credentials, a staging test, a one-shot cert in the current folder, auto-renewal, or deploying to a local or remote Apache or nginx server. Also when they ask how acme.sh stores its settings or renews and redeploys.
---

# ACME certificates with acme.sh

Set up a certificate end to end with acme.sh's own features: `--issue` with a DNS API, `--install-cert` with `--reloadcmd`, built-in deploy hooks and `--install-cronjob`. Your job is the intake, the preflight checks and explaining what acme.sh saved. Show every acme.sh command you run, so the user can rerun it without you.

`SKILL_DIR` is the directory holding this file. The scripts print their options with `-h`.

## Hard rules

- 🔐 **Never print, read or ask for credential values or private keys.** Tell the user where to put credentials. Check them by variable name only (`preflight.sh` does). Never `cat` `account.conf`, a `.key` file or a deploy target's key.
- 🧪 **Staging before production, every time.** Production runs only after a staging issue for the same names succeeds. Let's Encrypt rate limits are per week and easy to burn.
- ✋ **Ask before** installing acme.sh, installing the cron job, writing to system paths (`/etc/...`), or running anything on a remote host.
- 📝 **acme.sh never edits web server config.** Unlike `certbot --apache`, it only issues, copies and runs a reload command. Show the user the directives to point at the files; change server config only if they ask.

## 1. acme.sh installed?

Check for `~/.acme.sh/acme.sh` (or `$LE_WORKING_DIR`). If it's missing, offer to install it for the user running the step. Root is needed for a local web server install, so see "Which user" below first.

```bash
git clone --depth 1 https://github.com/acmesh-official/acme.sh.git /tmp/acme.sh-install
cd /tmp/acme.sh-install && ./acme.sh --install --nocron -m <email>   # email optional for Let's Encrypt
rm -rf /tmp/acme.sh-install
```

`--nocron` leaves renewal as a separate choice in step 6. The upstream one-liner (`curl https://get.acme.sh | sh -s email=...`) also works, if the user prefers it.

## 2. Intake

Ask these in one round (AskUserQuestion), with the defaults shown:

1. **Domains:** one or more names, all on one SAN cert. Optionally, an **alias zone** when the domain's own DNS has no API: each `_acme-challenge` name gets a permanent CNAME into a zone that does.
2. **CA, as `primary[,secondary]`:** e.g. `letsencrypt,google`. Default `letsencrypt` with no secondary. Offer a secondary whenever the cert renews (step 6). Choices: Let's Encrypt, ZeroSSL, Google, SSL.com or Actalis (`--server letsencrypt|zerossl|google|sslcom|actalis`, or any ACME directory URL). acme.sh's own default is ZeroSSL, so always pass `--server`. All but Let's Encrypt need an account: ZeroSSL gets its EAB keys from `--register-account -m <email>`, while Google (`gcloud publicca external-account-keys create`), SSL.com and Actalis issue EAB keys in their dashboards for `--register-account --eab-kid ... --eab-hmac-key ...`.
3. **DNS provider:** map it to its plugin (`ls ~/.acme.sh/dnsapi`, e.g. `dns_cloudns`, `dns_cf`, `dns_dgon`, `dns_aws`).
4. **Install type:**
   - **Staging test only**
   - **Cert files in the current folder**, then ask: **one-shot** (no renewal) or **auto-renew** into that folder
   - **Local web server** (Apache or nginx on this host)
   - **Remote web server** over SSH, or another built-in deploy hook (`ls ~/.acme.sh/deploy`: haproxy, nginx_proxy_manager, proxmoxve, synology_dsm and more)
5. **Key type:** EC P-256 (default, `-k ec-256`), or RSA (`-k 2048`) for very old clients.

### Which user

| Install type | Run acme.sh as |
|---|---|
| Staging, current folder, remote | the normal user |
| Local web server | root, or the normal user with a target directory it owns plus a sudoers rule for the reload command |

## 3. Credentials and preflight

```bash
bash "$SKILL_DIR/scripts/preflight.sh" -D <dns_api> [-a <alias-zone>] [-c letsencrypt|zerossl|google|sslcom|actalis] <domain> [<domain>...]
```

With a secondary CA, run it a second time with `-c <secondary>`. CAA has to allow both CAs.

It reports:

- the acme.sh version and default CA
- the DNS API's credential variables, by name, as set, saved or unset
- each missing `_acme-challenge` CNAME, as the exact record to add
- whether CAA allows the chosen CA, with the record to add if not
- the `-d`/`--domain-alias` arguments for `--issue`

**If credentials are unset,** show the user the variable names and the plugin's Docs line. Give them two ways to provide them, in their own terminal (suggest `! <command>` here):

- Export them once in the shell, before the first issue. The plugin saves them to `~/.acme.sh/account.conf` as `SAVED_<VAR>`.
- Or add them to `account.conf` directly, in the same `SAVED_<VAR>='...'` form. The file is mode 600.

Prefer an API user scoped to the one zone, and limited to this host's IP if the provider offers that.

Rerun preflight until it exits 0.

## 4. Issue

Use the args line from preflight:

```bash
acme.sh --issue --staging --dns <dns_api> <issue args> [-k 2048]
acme.sh --issue --server letsencrypt --force --dns <dns_api> <issue args> [-k 2048]
```

- Run the second command only if the staging issue succeeded. `--force` replaces the staging cert.
- For the staging-only install type, stop after the first command.
- The first `-d` names the cert: `~/.acme.sh/<first-domain>_ecc/`. A wildcard and its bare name share one challenge record and one CNAME.

## 5. Install or deploy

**File names:** default to `<name>.crt`, which is the full chain (leaf plus intermediates), and `<name>.key`. `<name>` is the first domain with a leading `*.` replaced by `wildcard.`. Use the user's own convention if they have one.

### Cert files in the current folder

- **One-shot:** copy the files, then remove the cert from acme.sh's renewal list. The copies in `~/.acme.sh` stay until deleted.

    ```bash
    cp ~/.acme.sh/'<first-domain>_ecc'/fullchain.cer "./<name>.crt"
    install -m 600 ~/.acme.sh/'<first-domain>_ecc'/'<first-domain>.key' "./<name>.key"
    acme.sh --remove --ecc -d '<first-domain>'
    ```

- **Auto-renew:** `--install-cert` saves these absolute paths, so each renewal rewrites the files here.

    ```bash
    acme.sh --install-cert --ecc -d '<first-domain>' \
      --fullchain-file "$PWD/<name>.crt" --key-file "$PWD/<name>.key"
    ```

### Local web server (as root)

Copy `reload.sh` to a stable path first. acme.sh stores the reload command and runs it at every renewal, so it must not point into a skills checkout.

```bash
install -m 755 "$SKILL_DIR/scripts/reload.sh" /usr/local/sbin/acme-reload.sh
acme.sh --install-cert --ecc -d '<first-domain>' \
  --fullchain-file /etc/pki/tls/certs/<name>.crt \
  --key-file /etc/pki/tls/private/<name>.key \
  --reloadcmd "bash /usr/local/sbin/acme-reload.sh /etc/pki/tls/certs/<name>.crt"
restorecon -v /etc/pki/tls/certs/<name>.crt /etc/pki/tls/private/<name>.key   # SELinux hosts
```

- Debian and Ubuntu paths: `/etc/ssl/certs`, `/etc/ssl/private`.
- For nginx, add `-t "nginx -t" -r "systemctl reload nginx"` to the reload command.
- `reload.sh` tests the config, reloads, and confirms the server sends the new cert. If the test fails, the server keeps running on the old cert and acme.sh logs a reload error. acme.sh has already replaced the files on disk by then, so fix the config before the next reload.
- Then show the config directives:
  - Apache 2.4.8+: `SSLCertificateFile .../<name>.crt` and `SSLCertificateKeyFile .../<name>.key`. No `SSLCertificateChainFile`, because the `.crt` already has the chain.
  - nginx: `ssl_certificate` and `ssl_certificate_key`.

### Remote web server (built-in `ssh` deploy hook)

Always set `DEPLOY_SSH_USE_SCP=yes`. Without it, the hook embeds the key in the remote command line (`echo "<key>" > file`), where it can show up in the remote process list.

```bash
export DEPLOY_SSH_USER=root DEPLOY_SSH_SERVER="web1.example.com web2.example.com" DEPLOY_SSH_USE_SCP=yes
export DEPLOY_SSH_FULLCHAIN=/etc/pki/tls/certs/<name>.crt DEPLOY_SSH_KEYFILE=/etc/pki/tls/private/<name>.key
export DEPLOY_SSH_REMOTE_CMD="apachectl configtest && systemctl reload httpd"
acme.sh --deploy --ecc -d '<first-domain>' --deploy-hook ssh
```

- **Access:** key-based SSH from this host to each server, as a user that can write those paths and run the reload. Test it with `ssh -o BatchMode=yes` before deploying.
- **Backups:** the hook backs up the remote files to `~/.acme_ssh_deploy/` on each server (`DEPLOY_SSH_BACKUP`, default yes).
- **Checking it:** afterwards, run `openssl s_client -connect <server>:443 -servername <domain>` and compare the expiry with the local cert.

## 6. Renewal

- **For** auto-renew in the current folder, a local server or a remote deploy, ask: **cron** or **manual**.
- **Cron:** `acme.sh --install-cronjob` runs daily and renews only what's due.
- **Manual:** show `acme.sh --list` for the due date, and the renew command: `acme.sh --renew --ecc -d '<first-domain>'`.
- **Notifications, always offered:** run `acme.sh --set-notify --notify-hook <mail|slack|teams|...> --notify-level 2` (`ls ~/.acme.sh/notify`). Level 2 reports renewals and errors. A failed renewal that nobody sees is the actual outage risk.

### Secondary CA (failover)

acme.sh has no automatic CA failover. Each cert renews only against the CA saved as `Le_API` in its conf. It doesn't need it often:

- A 90-day cert renews around day 60.
- The daily cron job retries every day after that.
- So a primary CA outage has about 30 days to clear before anything expires.

The secondary is for a primary that stays down, or that refuses the names.

**Set up now, while nothing is broken:**

1. **Register the secondary account.** Do this now so that failover never waits on a dashboard or an EAB key. `acme.sh --register-account --server <secondary> [-m <email>] [--eab-kid ... --eab-hmac-key ...]`
2. **Check CAA** for both CAs; preflight covers it with `-c`.
3. **Test the secondary once,** isolated from the real cert, because some CAs limit wildcards or SANs on free plans:

    ```bash
    t=$(mktemp -d)
    acme.sh --config-home "$t" --register-account --server <secondary> [EAB flags]
    acme.sh --config-home "$t" --issue --server <secondary> --dns <dns_api> <issue args>
    rm -rf "$t"
    ```

    Use `--staging` instead if the secondary has a staging server (Google: `--server googletest`). The isolated `--config-home` doesn't share credentials with `account.conf`, so the DNS API variables have to be exported for this run.
4. **Write the failover command into the hand-off.**

**Fail over** when the cert is within 14 days of expiry and renewals against the primary keep failing:

```bash
acme.sh --renew --ecc -d '<first-domain>' --server <secondary> --force
```

- `--renew --server` switches the cert's saved CA and keeps everything else: `--install-cert` paths, the reload command and deploy hooks all run as usual.
- Switch back after the primary recovers by running the same command with `--server <primary>`.
- Clients see a different issuer and chain. That only matters to clients that pin a CA.

## 7. Hand off

Tell the user, briefly:

- **Where the files are:** `~/.acme.sh/<first-domain>_ecc/`, and wherever they were installed or deployed.
- **What acme.sh saved, and why renewals need no flags:**
  - DNS plugins save credentials to `~/.acme.sh/account.conf` as `SAVED_<VAR>`.
  - `--install-cert` saves `Le_RealFullChainPath`, `Le_RealKeyPath` and `Le_ReloadCmd` to the cert's conf, `~/.acme.sh/<first-domain>_ecc/<first-domain>.conf`.
  - `--deploy-hook` saves `Le_DeployHook` and the hook's `SAVED_DEPLOY_*` settings to the same file.
  - Every successful renewal reinstalls, reloads and redeploys from those saved values.
  - A variable set in the environment overrides the saved one for that run, and the new value is then saved.
- **The renew command and the due date.**
- **With a secondary CA:** the failover command and the command to switch back, both with the real domain and CA names filled in.
- **How to retire it:**
  - `acme.sh --remove --ecc -d '<first-domain>'`
  - delete the `_ecc` folder
  - remove any alias CNAMEs and the scoped API user

## Common mistakes

| Mistake | Fix |
|---|---|
| Issued against ZeroSSL by accident | Always pass `--server letsencrypt`, or set it once with `acme.sh --set-default-ca --server letsencrypt`. |
| `--challenge-alias` with per-name CNAME targets | `--challenge-alias Z` writes the TXT record at `_acme-challenge.Z`. Per-name targets need `--domain-alias <exact name>`, which preflight prints. |
| A renewal didn't reach the server | Check that the cert's conf has `Le_ReloadCmd` or `Le_DeployHook`. Run `acme.sh --deploy` or `--install-cert` once to save them. |
| `--reloadcmd` points into a skills checkout or `/tmp` | Copy the script to `/usr/local/sbin` first. |
| Expecting acme.sh to fail over to another CA by itself | It doesn't. Fail over with `--renew --server <secondary> --force`, and set up notifications so you know when to. |
| Running `--issue --server <secondary>` for a live cert | Use `--renew --server`, which passes the saved install paths, reload command and deploy hooks through to the new issue. |
| A wildcard expected to cover the bare name | `*.example.com` doesn't cover `example.com`. Add both names. |
| `SSLCertificateChainFile` left pointing at an old chain | Remove it; the full chain is in the `.crt`. |
