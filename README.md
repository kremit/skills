# Claude Code Skills

Personal collection of Claude Code skills. Each directory with a `SKILL.md` is a skill; some also bundle helper scripts.

## Skills

### Claude Code utilities

- `sessions/`: list and manage Claude Code sessions
- `transcribe/`: write a running chat transcript to Markdown
- `test-harnesses/`: smoke-test harnesses, e.g. Playwright web checks
- `safety/`: behavior feedback notes

### Web

- `web/web-fetch/`: fetch pages through your own headless Chrome or Firefox with sentinel checks, print-ready PDFs with citation metadata, cloned profiles, a warm daemon and robots.txt reporting

### Desktop

- `desktop/poc-app/`: scaffold and build small POC apps: Tauri 2 + Vue tray apps for Linux and Windows, and Kotlin/Compose Android apps with a Glance widget
- `desktop/lens/`: circle part of the screen or an image, then read its text or look it up with Google Lens, through [lasso-search](https://github.com/kremit/lasso-search)

### Productivity

- `trello/`, `trello-daily-summary/`, `defer/`, `defer-trello/`: Trello access, daily summary, and deferred tasks
- `notification-checkup/`: daily notification review ritual
- `mailsubjects/`, `vpa/`, `project-review/`: workflow docs and scripts

### Security

- `security/project-security-example/`: example dependency audit skill: npm, composer and pip-audit (Python) on one repo or a folder of repos, with ranked fixes and issues shared across projects
- `security/security-recon/`: read-only server recon over SSH with drop-in CVE profiles (PHP, httpd, Node): versions, patch tells, IOCs, webshell patterns and a one-line verdict per host

### Data

- `data/dataset-recon/`: reconnaissance on an unfamiliar dataset: gather scattered docs, decode a sample (GDAL, wgrib2, ncdump, pandas) and write a short profile of contents, grid, size, cadence and quirks
- `data/research-assistant/`: research a business or event topic across approved sources (web, Google Drive, email, Slack, Trello, read-only databases, local docs) after a short intake, with Sonnet gathering and one Opus review pass

### Sysadmin

- `sysadmin/acme-cert/`: set up a TLS cert end to end with acme.sh by DNS-01: install acme.sh, CNAME alias zones, credentials, staging, one-shot or auto-renewed files, local or remote deploy
- `sysadmin/service-migration/`: research a system service and its dependencies, write a migration plan, and dry-run it into a VM or podman container

### Cloud VMs

- `cloud/digitalocean/`: spin up, inspect, and destroy droplets with cloud-init presets and TTL tagging
- `cloud/aws/`: EC2 instances with cloud-init presets and tag-based TTL
- `cloud/atlanticnet/`: Atlantic.net servers with shell bootstrap presets and TTL tracking
- `cloud/gthost/`: GTHost dedicated server stock, prices, orders and expiry checks; orders are dry runs only
- `lib/cloud/`: shared HTTP, TTL, and cloud-init helpers for the provider skills

## Conventions

- Scratch output from skills run inside this repo goes to `./tmp/`, which is gitignored.
- Design specs live in `docs/superpowers/specs/`.
