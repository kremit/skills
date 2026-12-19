---
name: project-security
description: Project security review. Finds git repos with package.json, composer.json, uv.lock, requirements*.txt or pyproject.toml in local project dirs and in the project-review registry, then runs npm audit, composer audit or pip-audit on their lockfiles and lists critical and high advisories, plus a read-only health layer and ranked fix suggestions with issues shared across projects. Remote GitHub repos are audited from committed lockfiles without cloning. Use when the user asks for a project security review, a dependency or vulnerability audit across projects, whether a project has known npm, Composer or Python vulnerabilities, lock or dependency health, outdated or abandoned packages, what to fix first, or when project-review runs its security layer.
---

# Project security review

## Scope first

Arguments to the skill pass straight to `audit.py`, so `/project-security . --detail` runs `audit.py . --detail`.

If the user gave no target, ask before running, with `AskUserQuestion`: this repo (`.`, the current directory), a project by name, or every project (all local clones plus the registry, a few minutes and many registry calls). Run `--all` only when they pick it; project-review passes `--all` itself.

```bash
SKILL_DIR=<directory containing this SKILL.md>
"$SKILL_DIR/audit.py" .                            # this repo or directory; in a folder of repos, each repo by its own name
"$SKILL_DIR/audit.py" ./web                        # a subdirectory; labels stay relative to the repo root
"$SKILL_DIR/audit.py" my-app                       # one project by name: its local clone, else its registry repo
"$SKILL_DIR/audit.py" . --detail                   # add a tree: project > fix command > package > advisories with links
"$SKILL_DIR/audit.py" . --detail --level low       # the tree down to low; --level alone implies --detail
"$SKILL_DIR/audit.py" --all                        # every local clone and registry repo; also -A or all
"$SKILL_DIR/audit.py" --all --local-only           # every local clone, skip the registry
"$SKILL_DIR/audit.py" --all --root ~/src           # other local roots, repeatable
"$SKILL_DIR/audit.py" . --no-health                # audits only, skip the health layer
```

- A target or `--all` (`-A`, or the target `all`) is required; a bare run exits 2, and so does a target together with `--all`. A target starting with `.`, `/` or `~`, or containing `/`, is a path; it must be a directory, and only it is scanned (no roots, no registry). Inside a git repo, its manifests are named after that repo. In a directory that isn't a repo, each git repo up to 2 levels below is audited under its own name, and a directory with no repos is audited as itself. Anything else is a project name: a local clone with that directory name wins, and the registry is used only when there's no clone. An unknown name exits 2.
- `--all --project NAME` (repeatable) limits the full scan to several names.
- `--detail` keeps the flat CRITICAL AND HIGH list and adds the DETAILS tree after it. Fix groups match the suggestions: an npm install target with every vulnerable package it pulls in, `npm audit fix`, or one Composer package at its highest fixed version. Each advisory line has its severity, GHSA, CVE or PKSA id, title and link. `--level critical|high|medium|low` sets the lowest severity in the tree, default high; `low` also includes unrated Python advisories.

Also runs as layer 4 of project-review: `~/.claude/skills/project-review/run.sh security`.

## What it scans

- **Local:** git repos at depth 1-2 under `~/dev/company/repo` and `~/dev/projects`, or `--root` (repeatable), or `PROJECT_AUDIT_ROOTS` as a colon-separated list. Manifests are found up to 3 levels inside each repo, skipping `vendor`, `node_modules`, `.venv`, `venv`, `__pycache__` and `site-packages`.
- **Registry:** every `git repo` in `~/dev/projects/meta/projects_report.csv`, or `--registry`, or `PROJECT_REGISTRY`. GitHub repos are audited from their lockfiles through `gh api`; a repo already cloned locally is audited once, from the clone. Other hosts, such as GitLab, are listed as skipped.
- **Audits:**
  - `npm audit --package-lock-only --ignore-scripts` on `package-lock.json` or `npm-shrinkwrap.json`
  - `composer audit --locked --no-plugins --no-scripts` on `composer.lock`
  - `pip-audit` on `uv.lock` and `requirements*.txt`, see Python below
  - yarn, pnpm and bun lockfiles are reported but not audited

Exit codes: 0 no critical or high findings, 3 critical or high findings, 5 an audit failed and no rated finding was found. Unrated Python advisories never produce 3.

## Python

- `uv.lock`: parsed with tomllib into `name==version` pins for packages from pypi.org or files.pythonhosted.org (host match, not substring); path, git, url, directory, editable and virtual sources are skipped, and other registries are counted in the note. Names or versions that are not plain tokens are dropped and counted in the note. uv itself is not needed.
- Duplicate pins (uv.lock forks, several requirements files) are deduped by PEP 503 name and version. If one name has several versions, the pins are split into as many temp files as needed and pip-audit runs once per file; findings are merged.
- `requirements*.txt`: only `==` pins are audited. Comments, markers, hashes and extras are stripped; `-e`, `-r`, `-c`, URLs and local paths are skipped. Unpinned lines are counted in the note, not audited.
- `pyproject.toml` with neither lock nor requirements is listed as `no lock`.
- Runs `pip-audit -r <tmp> --no-deps --disable-pip --format json`. If pip-audit is missing the row is `skipped` ("pip-audit not installed (pipx install pip-audit)"); the skill never installs it.
- pip-audit gives no severity. Advisories are recorded as `unknown`, shown in their own "Python advisories (no severity from pip-audit)" group, and never count toward the exit code.

## Health

On by default, `--no-health` skips it. Read only, never changes the exit code. Results go in each audit's `health` list (kind, package, detail, severity info or warn).

- Composer: `composer validate` (schema errors, stale lock), `composer outdated --locked --direct --major-only` (majors behind), abandoned packages.
- npm: `npm ls --package-lock-only` problems (missing, invalid, extraneous); direct dependencies a major behind from `npm outdated`, falling back to the lock version when `current` is missing. Capped at 40 packages per manifest, and the report says when capped.
- Python: unpinned requirement count; stale lock hint from comparing `pyproject.toml` `[project].dependencies` with the `uv.lock` root package `requires-dist` (names only, extras ignored), both directions, local and remote. uv is never called.
- Composer `outdated` is skipped, with a health note, when `composer.json` has repositories of type vcs, git, path, artifact or any non-composer type, and always for remote repos.
- npm names must match the npm naming pattern; git, URL, path, alias and `user/repo` specs are skipped, and names follow `--` on the command line.

## Suggestions and shared issues

At the end of the text report and in `latest.json`:
- **Shared issues:** advisories shared by 2 or more projects, one line per package and project set with its advisory ids (a count past 3), such as `guzzlehttp/guzzle: api, shop (15 advisories)`. Also the same package@version when no advisory line names that package, the same abandoned package, and the same package a major behind. In the JSON, advisory entries carry `key` (package), `advisories` and `projects`.
- **Vendor-wide:** after the suggestions, a separate VENDOR-WIDE section names one `composer update "vendor/*"` command when 3 or more packages from one vendor in one project have critical or high findings, such as Symfony. It stays within the composer.json constraints. The suggestion list itself is unchanged. In the JSON it's `vendor_wide`.
- **Suggestions:** one line per command, so no fix repeats: npm install targets group the packages they fix, `npm audit fix` is one line per project, and Composer takes the highest fixed version across a package's advisories. Up to 10 short lines, ranked critical and high fixes, shared issues, Python advisories, abandoned packages, then health. A replacement is named only when Composer's abandoned field gives one. Text only; never run them.

## Reading the report

The table lists one row per manifest, worst first, then each critical and high advisory with the installed version and the fix or affected range. npm versions come from the lockfile paths npm audit reports, so nested copies show as `5.4.21, 6.4.4`. The full report, including medium and low findings, abandoned packages, health, shared issues and suggestions, is written to `tmp/project-security/latest.json` at the root of the repo holding this skill (`~/dev/projects/skills/tmp/project-security/`, git-ignored) whatever the working directory, else `./project-security/latest.json` when the skill isn't in a git checkout. `--json PATH` overrides it. The JSON is an object with `audits`, `shared_issues`, `suggestions` and `vendor_wide`.

| Status | Meaning |
|---|---|
| `ok` | audited; the counts are the result |
| `no lock` | a manifest with no lockfile, so nothing could be audited |
| `skipped` | an unsupported lockfile, a missing tool, or a repo not on GitHub |
| `error` | the audit failed; the note has the reason |
| `lockfile not committed` | audited from a local lock that isn't in git, so the remote repo can't be audited and other clones may resolve different versions |

When reporting:
- Lead with critical and high, naming the project, package, installed version and fix.
- Group repeats of one package across projects.
- Say which projects couldn't be audited and why.

A remote audit covers the default branch as committed, not what's deployed on a server. For a host's running packages, use security-recon.

## Safety

- Read only. It never installs, updates or runs package scripts and Composer plugins, and remote repos are never cloned.
- The audits send each project's dependency names and versions to the npm registry and Packagist; pip-audit sends package names and versions to PyPI and OSV. `composer validate`, `composer outdated` and `npm outdated` also contact Packagist or the npm registry with package names.
- pip-audit always runs with `--no-deps --disable-pip` on a temp file of exact pins, so it never resolves, builds sdists or installs anything.
- Never run `npm audit fix`, `composer update` or a suggestion from this skill. Propose the fix and let the user apply it in the project.
