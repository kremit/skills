---
name: project-security-example
description: Example dependency audit skill. Runs npm audit, composer audit or pip-audit on the lockfiles of one repo or a folder of repos, lists critical and high advisories, and suggests ranked fixes with issues shared across projects. Use when the user asks for a dependency or vulnerability audit, whether a project has known npm, Composer or Python vulnerabilities, or what to fix first.
---

# Project security example

A shortened, standalone version of a private skill, kept here as an example. To use it, link this folder into `~/.claude/skills/`.

## Scope first

If the user gave no target, ask before running, with `AskUserQuestion`: this repo (`.`), another path, or a folder of repos. A folder of repos takes longer and makes many registry calls.

```bash
SKILL_DIR=<directory containing this SKILL.md>
"$SKILL_DIR/audit.py" .                        # this repo or directory
"$SKILL_DIR/audit.py" ./web                    # a subdirectory; labels stay relative to the repo root
"$SKILL_DIR/audit.py" ~/src ~/work             # folders of repos, each repo by its own name
"$SKILL_DIR/audit.py" . --detail               # add a tree: project > fix command > package > advisories with links
"$SKILL_DIR/audit.py" . --level low            # the tree down to low; --level alone implies --detail
```

At least one path is required. In a directory that isn't a repo, each git repo up to 2 levels below is audited; a directory with no repos is audited as itself. Manifests are found up to 3 levels inside a repo, skipping `vendor`, `node_modules`, virtualenvs and build output.

## What it runs

- `npm audit --package-lock-only --ignore-scripts` on `package-lock.json` or `npm-shrinkwrap.json`
- `composer audit --locked --no-plugins --no-scripts` on `composer.lock`
- `pip-audit --no-deps --disable-pip` on exact pins from `uv.lock` and `requirements*.txt`. Unpinned lines are counted, not audited. Packages from other indexes are skipped.
- yarn, pnpm and bun lockfiles are reported but not audited

A missing tool gives a `skipped` row; the skill never installs one. pip-audit has no severity, so Python advisories are listed in their own group as unrated and never count toward the exit code.

Exit codes: 0 no critical or high findings, 2 usage error, 3 critical or high findings, 5 an audit failed and no rated finding was found.

## Reading the report

- **Table:** one row per manifest, worst first. `no lock` means nothing could be audited, `skipped` an unsupported lockfile or missing tool, `error` a failed audit with the reason, and `lockfile not committed` a local lock that isn't in git.
- **Critical and high:** each advisory with its installed version and the fix or affected range.
- **Details:** with `--detail`, the tree grouped by the command that fixes each package.
- **Shared issues:** the same advisory, `package@version` or abandoned package in 2 or more projects.
- **Suggestions:** up to 10 lines, one per command, ranked: critical and high fixes, shared issues, Python advisories, abandoned packages.
- **Vendor-wide:** one `composer update "vendor/*"` command when 3 or more packages from a vendor need fixes in one project.

The full report, including medium and low findings, goes to `tmp/project-security-example/latest.json` in the repo holding this skill, or `./project-security-example/latest.json` outside a git checkout. `--json PATH` overrides it.

When reporting, lead with critical and high, naming the project, package, installed version and fix. Group repeats across projects, and say which projects couldn't be audited and why.

## Safety

- Read only. It never installs or updates anything, and never runs package scripts or Composer plugins.
- Dependency names and versions are sent to the npm registry, Packagist, and PyPI or OSV.
- Never run `npm audit fix`, `composer update` or a suggestion from this skill. Propose the fix and let the user apply it.

## Tests

```bash
cd "$SKILL_DIR" && python3 -m unittest discover -s tests -t .
```
