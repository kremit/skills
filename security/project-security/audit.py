#!/usr/bin/env python3
"""Dependency audit of local project clones and registry repos.

Finds git repos with package.json, composer.json, uv.lock, requirements*.txt or
pyproject.toml, then runs `npm audit`, `composer audit` or `pip-audit` against
their lockfiles. Remote registry repos on GitHub are audited from lockfiles
fetched with `gh api`, without cloning. A read only health layer (lock sync,
majors behind, unpinned requirements) and ranked suggestions follow the audits.

Read only: nothing is installed, no package scripts or Composer plugins run,
and pip-audit never resolves or installs. The audits send dependency lists to
the npm registry, Packagist, and PyPI or OSV.
"""

import argparse
import base64
import csv
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_ROOTS = ["~/dev/company/repo", "~/dev/projects"]
DEFAULT_REGISTRY = "~/dev/projects/meta/projects_report.csv"
SKIP_DIRS = {".git", "node_modules", "vendor", "bower_components", "dist", "build", ".cache",
             ".venv", "venv", "__pycache__", "site-packages"}
SEVERITIES = ["critical", "high", "medium", "low"]
NPM_LOCKS = ("package-lock.json", "npm-shrinkwrap.json")
OTHER_LOCKS = {"yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm", "bun.lockb": "bun"}
GITHUB = re.compile(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
EXIT_CLEAN, EXIT_FINDINGS, EXIT_ERROR = 0, 3, 5
LOOKUP_CAP = 40
PIP_AUDIT_MISSING = "pip-audit not installed (pipx install pip-audit)"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
VERSION_RE = re.compile(r"[A-Za-z0-9._!+]+")
PIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9._!+]+")
NPM_NAME_RE = re.compile(r"(@[a-z0-9._~-]+/)?[a-z0-9._~][a-z0-9._~-]*")
NPM_SKIP_SPECS = ("git", "http", "github:", "file:", "link:", "npm:", "workspace:")
PYPI_HOSTS = {"pypi.org", "files.pythonhosted.org"}
CUSTOM_REPO_NOTE = "skipped: custom repositories"


@dataclass
class Finding:
    package: str
    severity: str
    title: str
    cve: str = ""
    installed: str = ""
    affected: str = ""
    fix: str = ""
    link: str = ""
    advisory: str = ""


@dataclass
class HealthIssue:
    kind: str
    package: str
    detail: str
    severity: str = "info"


@dataclass
class Audit:
    project: str
    source: str
    manager: str
    path: str
    status: str = "ok"
    counts: dict = field(default_factory=lambda: {s: 0 for s in SEVERITIES})
    findings: list = field(default_factory=list)
    abandoned: list = field(default_factory=list)
    health: list = field(default_factory=list)
    note: str = ""


# ----- discovery


def find_repos(root: Path, depth: int = 2) -> list[Path]:
    """Directories holding .git at depth 1 or 2 under root; repos nested in a repo are skipped."""
    found: list[Path] = []
    if not root.is_dir():
        return found

    def walk(path: Path, level: int) -> None:
        for child in sorted(path.iterdir()):
            if not child.is_dir() or child.is_symlink() or child.name in SKIP_DIRS:
                continue
            if (child / ".git").exists():
                found.append(child)
            elif level < depth:
                walk(child, level + 1)

    walk(root, 1)
    return found


def requirements_files(path: Path) -> list[Path]:
    return sorted(p for p in path.glob("requirements*.txt") if p.is_file())


def has_manifest(path: Path) -> bool:
    names = ("package.json", "composer.json", "uv.lock", "pyproject.toml")
    return any((path / n).is_file() for n in names) or bool(requirements_files(path))


def find_manifests(repo: Path, depth: int = 3) -> list[Path]:
    """Directories within a repo holding a package, Composer or Python manifest."""
    out: list[Path] = []

    def walk(path: Path, level: int) -> None:
        if has_manifest(path):
            out.append(path)
        if level >= depth:
            return
        for child in sorted(path.iterdir()):
            if child.is_dir() and not child.is_symlink() and child.name not in SKIP_DIRS and not child.name.startswith("."):
                walk(child, level + 1)

    walk(repo, 0)
    return out


def remote_url(repo: Path) -> str:
    done = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "origin"], capture_output=True, text=True)
    return done.stdout.strip()


def github_slug(url: str) -> str | None:
    match = GITHUB.search(url or "")
    return f"{match[1]}/{match[2]}".lower() if match else None


def tracked(repo: Path, path: Path) -> bool:
    rel = str(path.relative_to(repo))
    done = subprocess.run(["git", "-C", str(repo), "ls-files", "--error-unmatch", rel], capture_output=True)
    return done.returncode == 0


def registry_repos(csv_path: Path) -> list[tuple[str, str]]:
    """(project id, git url) for every registry row with a repo."""
    rows = []
    with open(csv_path, newline="") as f:
        for row in csv.DictReader(f):
            url = (row.get("git repo") or "").strip()
            if url and ("://" in url or url.startswith("git@")):
                rows.append((row.get("id") or row.get("project name") or url, url))
    return rows


# ----- audits


def parse_npm(data: dict, versions: dict | None = None) -> tuple[dict, list[Finding]]:
    """versions: lock path to version, e.g. node_modules/vite -> 5.4.21; fills Finding.installed."""
    versions = versions or {}
    counts = {s: 0 for s in SEVERITIES}
    meta = data.get("metadata", {}).get("vulnerabilities", {})
    for key, value in meta.items():
        sev = "medium" if key == "moderate" else key
        if sev in counts:
            counts[sev] += int(value)
    findings = []
    for name, vuln in data.get("vulnerabilities", {}).items():
        advisories = [v for v in vuln.get("via", []) if isinstance(v, dict)]
        if not advisories:
            continue  # only pulled in by another vulnerable package
        found = {versions[n] for n in vuln.get("nodes") or [] if versions.get(n)}
        installed = ", ".join(sorted(found, key=padded))
        fix = vuln.get("fixAvailable")
        fix_text = "" if fix is False else f"{fix['name']}@{fix['version']}{' (major)' if fix.get('isSemVerMajor') else ''}" if isinstance(fix, dict) else "npm audit fix"
        for adv in advisories:
            sev = adv.get("severity", vuln.get("severity", ""))
            findings.append(Finding(
                package=name, severity="medium" if sev == "moderate" else sev, title=adv.get("title", ""), installed=installed,
                affected=adv.get("range", ""), fix=fix_text, link=adv.get("url", ""),
                advisory=(adv.get("url") or "").rstrip("/").rsplit("/", 1)[-1] if "GHSA-" in (adv.get("url") or "") else "",
            ))
    return counts, findings


def composer_versions(lock: Path) -> dict:
    try:
        data = json.loads(lock.read_text())
    except (OSError, ValueError):
        return {}
    return {p["name"]: p.get("version", "") for key in ("packages", "packages-dev") for p in data.get(key, [])}


def parse_composer(data: dict, versions: dict) -> tuple[dict, list[Finding], list[str]]:
    counts = {s: 0 for s in SEVERITIES}
    findings = []
    for name, advisories in (data.get("advisories") or {}).items():
        for adv in advisories:
            sev = (adv.get("severity") or "medium").lower()
            counts[sev if sev in counts else "medium"] += 1
            findings.append(Finding(
                package=name, severity=sev, title=adv.get("title", ""), cve=adv.get("cve") or "",
                installed=versions.get(name, ""), affected=adv.get("affectedVersions", ""), link=adv.get("link", ""),
                advisory=adv.get("advisoryId") or "",
            ))
    abandoned = data.get("abandoned") or {}
    gone = [f"{k} (use {v})" if v else k for k, v in abandoned.items()] if isinstance(abandoned, dict) else []
    return counts, findings, gone


def run_json(command: list[str], cwd: Path) -> tuple[dict | None, str]:
    """Runs an audit; both tools exit nonzero when they find something, so only bad JSON is an error."""
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return None, "timed out"
    start = done.stdout.find("{")
    try:
        return json.loads(done.stdout[start:]) if start >= 0 else None, done.stderr.strip()[-300:]
    except ValueError:
        return None, (done.stderr or done.stdout).strip()[-300:]


def audit_npm(audit: Audit, path: Path) -> Audit:
    if not shutil.which("npm"):
        audit.status, audit.note = "skipped", "npm not installed"
        return audit
    data, err = run_json(["npm", "audit", "--json", "--package-lock-only", "--ignore-scripts"], path)
    if data is None or "error" in data:
        audit.status = "error"
        audit.note = (data or {}).get("error", {}).get("summary", "") if data else err
        return audit
    audit.counts, audit.findings = parse_npm(data, npm_lock_paths(path))
    return audit


def audit_composer(audit: Audit, path: Path) -> Audit:
    if not shutil.which("composer"):
        audit.status, audit.note = "skipped", "composer not installed"
        return audit
    command = ["composer", "audit", "--locked", "--format=json", "--no-interaction", "--no-plugins", "--no-scripts", "--abandoned=report"]
    data, err = run_json(command, path)
    if data is None and "No packages" in err:
        audit.note = "no packages in the lockfile"
        return audit
    if data is None:
        audit.status, audit.note = "error", err
        return audit
    audit.counts, audit.findings, audit.abandoned = parse_composer(data, composer_versions(path / "composer.lock"))
    return audit


# ----- python


def canon(name: str) -> str:
    """PEP 503 normalized name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def safe_pin(name, version) -> str | None:
    """name==version only when both are plain tokens, so file content can't inject options."""
    if isinstance(name, str) and isinstance(version, str) and NAME_RE.fullmatch(name) and VERSION_RE.fullmatch(version):
        return f"{name}=={version}"
    return None


def pypi_index(url) -> bool:
    return isinstance(url, str) and (urllib.parse.urlparse(url).hostname or "") in PYPI_HOSTS


def parse_uv_lock(text: str) -> tuple[list[str], list[str]]:
    """(name==version pins, notes) for PyPI registry packages; path, git, url, directory, editable and virtual sources are skipped."""
    pins: list[str] = []
    dropped = foreign = 0
    for pkg in tomllib.loads(text).get("package", []):
        source = pkg.get("source")
        registry = source.get("registry") if isinstance(source, dict) else None
        if registry is None:
            continue
        if not pypi_index(registry):
            foreign += 1
            continue
        pin = safe_pin(pkg.get("name"), pkg.get("version"))
        if pin:
            pins.append(pin)
        else:
            dropped += 1
    notes = []
    if dropped:
        notes.append(f"invalid entries dropped: {dropped}")
    if foreign:
        notes.append(f"non-PyPI packages skipped: {foreign}")
    return pins, notes


def split_pins(pins: list[str]) -> list[list[str]]:
    """Dedupes canonical name==version pins and spreads them so no name repeats within one list."""
    seen: set[tuple[str, str]] = set()
    files: list[dict[str, str]] = []
    for pin in sorted(pins):
        name, _, version = pin.partition("==")
        key = (canon(name), version)
        if key in seen:
            continue
        seen.add(key)
        target = next((f for f in files if key[0] not in f), None)
        if target is None:
            target = {}
            files.append(target)
        target[key[0]] = version
    return [[f"{n}=={v}" for n, v in f.items()] for f in files]


def parse_requirements(text: str) -> tuple[list[str], int]:
    """(name==version pins, count of unpinned requirements); options, URLs and local paths are ignored."""
    pins: list[str] = []
    unpinned = 0
    pattern = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9._!+]+)")
    for raw in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(^|\s)#.*", "", raw)
        line = re.split(r"\s--", line.split(";")[0])[0].strip()
        if not line or line.startswith(("-", ".", "~")) or "/" in line or " @ " in line:
            continue
        match = pattern.fullmatch(line)
        if match:
            pins.append(f"{match[1]}=={match[2]}")
        else:
            unpinned += 1
    return pins, unpinned


def parse_pip_audit(data: dict) -> list[Finding]:
    """pip-audit has no severity, so every advisory is recorded as unknown."""
    findings = []
    for dep in data.get("dependencies", []):
        for vuln in dep.get("vulns") or []:
            ident = vuln.get("id", "")
            cve = next((a for a in vuln.get("aliases", []) if a.startswith("CVE-")), "")
            text = (vuln.get("description") or ident).strip()
            title = text.splitlines()[0][:120] if text else ident
            findings.append(Finding(
                package=dep.get("name", ""), severity="unknown", title=title, cve=cve, installed=dep.get("version", ""),
                fix=", ".join(vuln.get("fix_versions") or []), link=f"https://osv.dev/vulnerability/{ident}" if ident else "",
                advisory=ident,
            ))
    return findings


def run_pip_audit(audit: Audit, pins: list[str], unpinned: int = 0, notes: list[str] | None = None) -> Audit:
    """Audits exact pins only: --no-deps and --disable-pip keep it from resolving or installing anything."""
    if not shutil.which("pip-audit"):
        audit.status, audit.note = "skipped", PIP_AUDIT_MISSING
        return audit
    notes = list(notes or [])
    valid = [p for p in pins if PIN_RE.fullmatch(p)]
    if len(valid) < len(pins):
        notes.append(f"invalid entries dropped: {len(pins) - len(valid)}")
    if unpinned:
        notes.append(f"{unpinned} unpinned requirements not audited")
    if not valid:
        audit.note = "; ".join(["nothing pinned to audit", *notes])
        return audit
    findings: list[Finding] = []
    with tempfile.TemporaryDirectory(prefix="project-security-") as tmp:
        for n, group in enumerate(split_pins(valid)):
            req = Path(tmp) / f"requirements-{n}.txt"
            req.write_text("\n".join(sorted(group)) + "\n")
            command = ["pip-audit", "-r", str(req), "--no-deps", "--disable-pip", "--format", "json", "--progress-spinner", "off"]
            data, err = run_json(command, Path(tmp))
            if data is None:
                audit.status, audit.note = "error", err
                return audit
            findings += parse_pip_audit(data)
    audit.findings = findings
    audit.note = "; ".join(notes)
    return audit


def audit_python(project: str, source: str, path: Path, label: str, repo: Path | None, health: bool) -> list[Audit]:
    results = []
    uv_lock = path / "uv.lock"
    reqs = requirements_files(path)
    unpinned = 0
    if uv_lock.is_file():
        audit = Audit(project, source, "uv", label)
        try:
            pins, notes = parse_uv_lock(uv_lock.read_text())
            run_pip_audit(audit, pins, 0, notes)
        except (OSError, ValueError) as err:
            audit.status, audit.note = "error", f"uv.lock unreadable: {err}"
        results.append(audit)
    if reqs:
        audit = Audit(project, source, "pip", label)
        pins: list[str] = []
        for req in reqs:
            try:
                got, loose = parse_requirements(req.read_text())
            except OSError:
                continue
            pins += got
            unpinned += loose
        run_pip_audit(audit, pins, unpinned)
        results.append(audit)
    if (path / "pyproject.toml").is_file() and not uv_lock.is_file() and not reqs:
        audit = Audit(project, source, "python", label, "no lock", note="no uv.lock or requirements to audit")
        results.append(audit)
    if health and results:
        pip = next((a for a in results if a.manager == "pip"), None)
        for issue in health_python(path, unpinned, reqs[0].name if len(reqs) == 1 else "requirements*.txt"):
            (pip if issue.kind == "unpinned" and pip else results[0]).health.append(issue)
    return results


# ----- health


def run_text(command: list[str], cwd: Path) -> str:
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return ""
    return f"{done.stdout}\n{done.stderr}"


def major(version: str) -> int | None:
    match = re.match(r"v?(\d+)", version or "")
    return int(match[1]) if match else None


def parse_composer_validate(output: str) -> list[HealthIssue]:
    issues = []
    severity = "info"
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("#"):
            severity = "warn" if "error" in line.lower() else "info"
        elif line.startswith("- "):
            if "lock file is not up to date" in line.lower():
                issues.append(HealthIssue("lock-stale", "composer.lock", line[2:], "warn"))
            else:
                issues.append(HealthIssue("validate", "composer.json", line[2:], severity))
    return issues


def parse_composer_outdated(data: dict) -> list[HealthIssue]:
    return [HealthIssue("major-behind", p["name"], f"{p.get('version', '')} -> {p.get('latest', '')}")
            for p in data.get("locked", []) if p.get("name")]


def custom_repositories(path: Path) -> bool:
    """True when composer.json lists any repository that is not a plain composer type; unreadable counts as custom."""
    try:
        repos = json.loads((path / "composer.json").read_text()).get("repositories") or []
    except (OSError, ValueError, AttributeError):
        return True
    for entry in repos.values() if isinstance(repos, dict) else repos:
        if isinstance(entry, dict) and not all(isinstance(v, bool) for v in entry.values()) and entry.get("type") != "composer":
            return True
    return False


def health_composer(path: Path, remote: bool = False) -> list[HealthIssue]:
    if not shutil.which("composer"):
        return []
    safe = ["--no-interaction", "--no-plugins", "--no-scripts"]
    issues = parse_composer_validate(run_text(["composer", "validate", "--no-check-publish", *safe], path))
    if remote or custom_repositories(path):
        issues.append(HealthIssue("skipped", "composer outdated", "skipped: remote repo" if remote else CUSTOM_REPO_NOTE))
        return issues
    data, err = run_json(["composer", "outdated", "--locked", "--direct", "--major-only", "--format=json", *safe], path)
    if data is not None:
        issues += parse_composer_outdated(data)
    return issues


def parse_npm_ls(data: dict) -> list[HealthIssue]:
    seen: list[str] = []

    def walk(node: dict) -> None:
        for problem in node.get("problems", []) or []:
            if problem not in seen:
                seen.append(problem)
        for child in (node.get("dependencies") or {}).values():
            if isinstance(child, dict):
                walk(child)

    walk(data)
    issues = []
    for problem in seen:
        match = re.match(r"(missing|invalid|extraneous): (@?[^@\s,]+)", problem)
        issues.append(HealthIssue("lock-sync", match[2] if match else "", problem, "warn"))
    return issues


def npm_direct(path: Path) -> list[str]:
    try:
        data = json.loads((path / "package.json").read_text())
    except (OSError, ValueError):
        return []
    deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
    return [n for n, spec in deps.items()
            if NPM_NAME_RE.fullmatch(str(n)) and not str(spec).startswith(NPM_SKIP_SPECS) and ("/" not in str(spec) or str(spec).startswith("@"))]


def npm_lock_paths(path: Path) -> dict:
    """Lock v2/v3 package paths to versions, nested copies included."""
    try:
        data = json.loads((next(path / n for n in NPM_LOCKS if (path / n).is_file())).read_text())
    except (OSError, ValueError, StopIteration):
        return {}
    return {k: v.get("version", "") for k, v in (data.get("packages") or {}).items() if k and isinstance(v, dict)}


def npm_lock_versions(path: Path) -> dict:
    try:
        data = json.loads((next(path / n for n in NPM_LOCKS if (path / n).is_file())).read_text())
    except (OSError, ValueError, StopIteration):
        return {}
    versions = {k.removeprefix("node_modules/"): v.get("version", "") for k, v in (data.get("packages") or {}).items() if k.startswith("node_modules/")}
    return versions or {k: v.get("version", "") for k, v in (data.get("dependencies") or {}).items()}


def health_npm(path: Path) -> list[HealthIssue]:
    if not shutil.which("npm"):
        return []
    issues = []
    data, err = run_json(["npm", "ls", "--package-lock-only", "--ignore-scripts", "--json", "--all"], path)
    if data is not None:
        issues += parse_npm_ls(data)
    names = npm_direct(path)
    checked = names[:LOOKUP_CAP]
    if len(names) > len(checked):
        issues.append(HealthIssue("capped", "npm outdated", f"checked {len(checked)} of {len(names)} direct dependencies"))
    if checked:
        data, err = run_json(["npm", "outdated", "--ignore-scripts", "--json", "--", *checked], path)
        locks = npm_lock_versions(path)
        for name, info in (data or {}).items():
            info = info[0] if isinstance(info, list) and info else info
            if not isinstance(info, dict):
                continue
            current = info.get("current") or locks.get(name, "")
            now, latest = major(current), major(info.get("latest", ""))
            if now is not None and latest is not None and latest > now:
                issues.append(HealthIssue("major-behind", name, f"{current} -> {info['latest']}"))
    return issues


def requirement_name(spec) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec) if isinstance(spec, str) else None
    return canon(match[1]) if match else ""


def lock_sync_issues(path: Path) -> list[HealthIssue]:
    """Compares pyproject dependencies with the uv.lock root package; never runs uv."""
    try:
        project = tomllib.loads((path / "pyproject.toml").read_text()).get("project") or {}
        lock = tomllib.loads((path / "uv.lock").read_text())
    except (OSError, ValueError):
        return []
    if "dependencies" in (project.get("dynamic") or []):
        return []
    root = next((p for p in lock.get("package", []) if isinstance(p.get("source"), dict)
                 and "." in (p["source"].get("virtual"), p["source"].get("editable"))), None)
    metadata = (root or {}).get("metadata")
    if not isinstance(metadata, dict):
        return []
    declared = {requirement_name(r) for r in project.get("dependencies") or []} - {""}
    locked = {canon(r["name"]) for r in metadata.get("requires-dist") or []
              if isinstance(r, dict) and isinstance(r.get("name"), str) and "extra ==" not in str(r.get("marker", ""))}
    issues = []
    if declared - locked:
        issues.append(HealthIssue("lock-stale", "uv.lock", f"lock may be stale: {', '.join(sorted(declared - locked))} in pyproject not in uv.lock", "warn"))
    if locked - declared:
        issues.append(HealthIssue("lock-stale", "uv.lock", f"lock may be stale: {', '.join(sorted(locked - declared))} in uv.lock not in pyproject", "warn"))
    return issues


def health_python(path: Path, unpinned: int, req_name: str = "requirements.txt") -> list[HealthIssue]:
    issues = []
    if unpinned:
        issues.append(HealthIssue("unpinned", req_name, f"{unpinned} unpinned requirements"))
    return issues + lock_sync_issues(path)


def audit_dir(project: str, source: str, path: Path, label: str, repo: Path | None = None, health: bool = False, remote: bool = False) -> list[Audit]:
    """One audit per package manager found in a directory."""
    results = []
    if (path / "package.json").is_file():
        audit = Audit(project, source, "npm", label)
        lock = next((path / n for n in NPM_LOCKS if (path / n).is_file()), None)
        other = next((tool for name, tool in OTHER_LOCKS.items() if (path / name).is_file()), None)
        if lock:
            results.append(audit_npm(audit, path))
            if repo and not tracked(repo, lock):
                audit.note = (audit.note + "; " if audit.note else "") + "lockfile not committed"
            if health:
                audit.health += health_npm(path)
        elif other:
            audit.status, audit.note = "skipped", f"{other} lockfile; only npm locks are audited"
            results.append(audit)
        elif _has_dependencies(path / "package.json"):
            audit.status, audit.note = "no lock", "no package-lock.json to audit"
            results.append(audit)
    if (path / "composer.json").is_file():
        audit = Audit(project, source, "composer", label)
        lock = path / "composer.lock"
        if lock.is_file():
            results.append(audit_composer(audit, path))
            if repo and not tracked(repo, lock):
                audit.note = (audit.note + "; " if audit.note else "") + "lockfile not committed"
            if health:
                audit.health += [HealthIssue("abandoned", s.split(" (use ")[0], s, "warn") for s in audit.abandoned]
                audit.health += health_composer(path, remote)
        else:
            audit.status, audit.note = "no lock", "no composer.lock to audit"
            results.append(audit)
    return results + audit_python(project, source, path, label, repo, health)


def _has_dependencies(package_json: Path) -> bool:
    try:
        data = json.loads(package_json.read_text())
    except (OSError, ValueError):
        return False
    return bool(data.get("dependencies") or data.get("devDependencies"))


def audit_local(repo: Path, depth: int, health: bool = False) -> list[Audit]:
    results = []
    for path in find_manifests(repo, depth):
        label = str(path.relative_to(repo)) if path != repo else "."
        results += audit_dir(repo.name, f"local {repo}", path, label, repo, health)
    return results


def repo_root(path: Path) -> Path | None:
    done = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None


def audit_path(path: Path, depth: int, health: bool = False) -> list[Audit]:
    """One directory: its manifests, labeled relative to the enclosing repo, named after it."""
    repo = repo_root(path)
    base = repo or path
    results = []
    for manifest in find_manifests(path, depth):
        label = str(manifest.relative_to(base)) if manifest != base else "."
        results += audit_dir(base.name, f"local {base}", manifest, label, repo, health)
    return results


def gh_raw(slug: str, path: str) -> bytes | None:
    """File bytes from the contents API; files it won't inline are refetched as raw."""
    endpoint = f"repos/{slug}/contents/{path}"
    done = subprocess.run(["gh", "api", endpoint], capture_output=True, text=True)
    if done.returncode != 0:
        return None
    try:
        meta = json.loads(done.stdout)
        content = meta.get("content") or ""
        if meta.get("encoding") == "base64" and (content or not meta.get("size")):
            return base64.b64decode(content)
    except (ValueError, AttributeError):
        return None
    raw = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw", endpoint], capture_output=True)
    return raw.stdout if raw.returncode == 0 else None


def audit_remote(project: str, slug: str, depth: int, health: bool = False) -> list[Audit]:
    """Audits a GitHub repo from its committed lockfiles, without cloning it."""
    done = subprocess.run(["gh", "api", f"repos/{slug}/git/trees/HEAD?recursive=1", "--jq", ".tree[] | select(.type == \"blob\") | .path"], capture_output=True, text=True)
    if done.returncode != 0:
        return [Audit(project, f"github {slug}", "-", ".", "error", note=done.stderr.strip()[-200:])]
    wanted = {"package.json", "composer.json", "composer.lock", "uv.lock", "pyproject.toml", *NPM_LOCKS, *OTHER_LOCKS}
    files = [p for p in done.stdout.split() if (Path(p).name in wanted or fnmatch.fnmatch(Path(p).name, "requirements*.txt")) and len(Path(p).parts) <= depth + 1
             and not SKIP_DIRS.intersection(Path(p).parts[:-1])]
    results = []
    with tempfile.TemporaryDirectory(prefix="project-security-") as tmp:
        dirs = sorted({str(Path(p).parent) for p in files})
        for rel in dirs:
            target = Path(tmp) / rel
            target.mkdir(parents=True, exist_ok=True)
            for p in files:
                if str(Path(p).parent) == rel:
                    data = gh_raw(slug, p)
                    if data is not None:
                        (target / Path(p).name).write_bytes(data)
            results += audit_dir(project, f"github {slug}", target, rel, None, health, remote=True)
    return results


# ----- shared issues and suggestions


def where(a: Audit) -> str:
    return a.project if a.path in (".", "") else f"{a.project}/{a.path}"


def ident(f: Finding) -> str:
    return f.cve or f.advisory or ""


def split_abandoned(entry: str) -> tuple[str, str]:
    name, _, rest = entry.partition(" (use ")
    return name, rest.removesuffix(")")


def vtuple(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", re.split(r"[-+]", version or "")[0])[:3])


def padded(version: str) -> tuple[int, ...]:
    return (vtuple(version) + (0, 0, 0))[:3]


HYPHEN_RANGE = re.compile(r"\s*v?(\d[\w.]*)\s+-\s+v?(\d[\w.]*)\s*")


def hyphen_fix(low: str, high: str, current: tuple) -> str:
    """Composer 'A - B': a full B is inclusive, so the fix is '>B'; a partial B like 2.0 means <2.1."""
    if padded(low) > current:
        return ""
    parts = vtuple(high)
    if len(parts) >= 3:
        return f">{high}" if current <= padded(high) else ""
    if not parts:
        return ""
    bumped = ".".join(map(str, parts[:-1] + (parts[-1] + 1,)))
    return bumped if current < padded(bumped) else ""


def fix_phrase(target: str) -> str:
    return f"past {target[1:]}" if target.startswith(">") else f"to {target}"


def fix_from_range(affected: str, installed: str) -> str:
    """Lowest fixed bound of the affected-range clauses that contain the installed version.

    Returns 'X' for an exclusive '<X' bound, or '>X' when only 'above X' is known (hyphen ranges).
    """
    if not vtuple(installed):
        return ""
    current = padded(installed)
    fixes = []
    for clause in re.split(r"\|\|?", affected or ""):
        hyphen = HYPHEN_RANGE.fullmatch(clause)
        if hyphen:
            fixes += [f for f in [hyphen_fix(hyphen[1], hyphen[2], current)] if f]
            continue
        uppers = re.findall(r"(?<![<>=!])<\s*(\d[\w.]*)", clause)
        lower = re.search(r"(>=?)\s*(\d[\w.]*)", clause)
        if lower and not (padded(lower[2]) <= current if lower[1] == ">=" else padded(lower[2]) < current):
            continue
        fixes += [u for u in uppers if current < padded(u)]
    return min(fixes, key=padded) if fixes else ""


def bump_level(installed: str, target: str) -> str:
    a, b = vtuple(installed), vtuple(target)
    if not a or not b:
        return ""
    return "major" if a[0] != b[0] else "minor" if a[1:2] != b[1:2] else "patch level"


def shared_issues(audits: list[Audit]) -> list[dict]:
    """Issues seen in 2 or more projects.

    advisory: one entry per package and project set, listing its shared advisory ids.
    package: the same package@version, only for packages no advisory entry names.
    abandoned, major-behind: the same package in 2 or more projects.
    """
    by_id: dict[str, dict] = {}
    groups: dict[tuple[str, str], set] = {}
    for a in audits:
        for f in a.findings:
            if ident(f):
                g = by_id.setdefault(ident(f), {"projects": set(), "packages": set()})
                g["projects"].add(a.project)
                g["packages"].add(f.package)
            if f.installed:
                groups.setdefault(("package", f"{f.package}@{f.installed}"), set()).add(a.project)
        for entry in a.abandoned:
            groups.setdefault(("abandoned", split_abandoned(entry)[0]), set()).add(a.project)
        for h in a.health:
            if h.kind == "major-behind":
                groups.setdefault(("major-behind", h.package), set()).add(a.project)
    folded: dict[tuple[str, frozenset], list] = {}
    for adv, g in by_id.items():
        if len(g["projects"]) >= 2:
            folded.setdefault((", ".join(sorted(g["packages"])), frozenset(g["projects"])), []).append(adv)
    shared = [{"kind": "advisory", "key": pkg, "advisories": sorted(ids), "projects": sorted(projects)} for (pkg, projects), ids in folded.items()]
    named = {pkg for s in shared for pkg in s["key"].split(", ")}
    for (kind, key), projects in groups.items():
        if len(projects) < 2 or (kind == "package" and key.rsplit("@", 1)[0] in named):
            continue
        shared.append({"kind": kind, "key": key, "projects": sorted(projects)})
    kinds = ["advisory", "package", "abandoned", "major-behind"]
    return sorted(shared, key=lambda s: (kinds.index(s["kind"]), -len(s["projects"]), -len(s.get("advisories", ())), s["key"]))


def advisory_label(ids: list[str]) -> str:
    n = len(ids)
    return f"{n} advisor{'y' if n == 1 else 'ies'}" + (f": {', '.join(ids)}" if n <= 3 else "")


def shared_line(s: dict) -> str:
    names = ", ".join(s["projects"])
    if s["kind"] == "advisory":
        return f"{s['key']}: {names} ({advisory_label(s['advisories'])})"
    label = {"package": "same version", "abandoned": "abandoned", "major-behind": "major behind"}[s["kind"]]
    return f"{label} {s['key']}: {names}"


def _tip_key(a: Audit, f: Finding) -> tuple:
    """One tip per command: npm install target, npm audit fix per project, composer package."""
    if a.manager == "composer":
        return ("composer", f.package)
    if "@" in f.fix:
        return ("npm-install", f.fix)
    if f.fix:
        return ("npm-fix", where(a))
    return ("none", a.manager, f.package)


def fixes_label(ids: list[str]) -> str:
    return f"fixes {', '.join(ids)}" if len(ids) <= 3 else f"fixes {len(ids)} advisories"


def _critical_tips(audits: list[Audit]) -> tuple[list[tuple], set, set]:
    groups: dict[tuple, dict] = {}
    for a in audits:
        for f in a.findings:
            if f.severity not in ("critical", "high"):
                continue
            g = groups.setdefault(_tip_key(a, f), {"where": [], "ids": [], "packages": [], "sev": 9, "installed": [], "targets": [], "fix": f.fix})
            label = ident(f) or f.title
            for bucket, value in (("where", where(a)), ("ids", label), ("packages", f.package)):
                if value not in g[bucket]:
                    g[bucket].append(value)
            g["installed"].append(f.installed)
            if a.manager == "composer":
                g["targets"].append((label, fix_from_range(f.affected, f.installed)))
            g["sev"] = min(g["sev"], SEVERITIES.index(f.severity))
    tips, ids, packages = [], set(), set()
    for key, g in groups.items():
        names = ", ".join(sorted(g["packages"]))
        fixes = fixes_label(g["ids"])
        if key[0] == "composer":
            known = [t for _, t in g["targets"] if t]
            target = max(known, key=padded) if known else ""
            missing = sorted({i for i, t in g["targets"] if not t})
            versions = [v for v in g["installed"] if vtuple(v)]
            level = bump_level(min(versions, key=vtuple), target) if versions and target else ""
            if target:
                text = f"composer update {key[1]} {fix_phrase(target)}"
                detail = fixes + (f", {level}" if level else "") + (f"; no fixed version known for {', '.join(missing)}" if missing else "")
            else:
                text = f"composer update {key[1]}"
                detail = f"{fixes}; no fixed version known"
        elif key[0] == "npm-install":
            major = "(major)" in key[1]
            text = f"npm install {key[1].replace(' (major)', '')}"
            detail = (f"{names}: " if len(g["packages"]) > 1 else "") + fixes + (", major" if major else "")
        elif key[0] == "npm-fix":
            text = g["fix"]
            detail = f"for {names}, {fixes}"
        else:
            text = f"no fix yet for {names}; consider replacing it"
            detail = ", ".join(g["ids"])
        tips.append((g["sev"], -len(g["where"]), f"{text} in {', '.join(g['where'])} ({detail})"))
        ids.update(g["ids"])
        packages.update(g["packages"])
    return sorted(tips), ids, packages


def _python_tips(audits: list[Audit]) -> tuple[list[str], set, set]:
    groups: dict[tuple, dict] = {}
    for a in audits:
        for f in a.findings:
            if f.severity != "unknown":
                continue
            fix = f.fix.split(",")[0].strip()
            g = groups.setdefault((a.manager, f.package, fix), {"where": [], "ids": []})
            if where(a) not in g["where"]:
                g["where"].append(where(a))
            if (ident(f) or f.advisory) not in g["ids"]:
                g["ids"].append(ident(f) or f.advisory)
    tips, ids, packages = [], set(), set()
    for (manager, package, fix), g in sorted(groups.items(), key=lambda kv: (-len(kv[1]["where"]), kv[0])):
        label = f"fixes {', '.join(g['ids'])}; severity unknown"
        if not fix:
            text = f"no fixed version listed for {package} in {', '.join(g['where'])} ({label})"
        elif manager == "uv":
            text = f"uv lock --upgrade-package {package} to {fix} in {', '.join(g['where'])} ({label})"
        else:
            text = f"bump {package} to {fix} in {', '.join(g['where'])} ({label})"
        tips.append(text)
        ids.update(g["ids"])
        packages.add(package)
    return tips, ids, packages


def suggestions(audits: list[Audit], limit: int = 10) -> list[dict]:
    """Ranked text suggestions: critical or high fixes, shared issues, python advisories, abandoned, health."""
    tips: list[dict] = []
    critical, ids, packages = _critical_tips(audits)
    tips += [{"tier": "critical", "text": t[2]} for t in critical]
    python, python_ids, python_packages = _python_tips(audits)
    replacement = {split_abandoned(e)[0]: split_abandoned(e)[1] for a in audits for e in a.abandoned}
    covered = ids | python_ids
    packages |= python_packages
    shared = shared_issues(audits)
    by_advisory = {(frozenset(s["projects"]), p) for s in shared if s["kind"] == "advisory" for p in s["key"].split(", ")}
    for s in shared:
        names = ", ".join(s["projects"])
        open_ids = [i for i in s.get("advisories", ()) if i not in covered]
        if s["kind"] == "advisory" and open_ids:
            text = f"fix {s['key']} once ({advisory_label(open_ids).split(':')[0]}); it affects {names}"
        elif s["kind"] == "package" and s["key"].rsplit("@", 1)[0] not in packages and (frozenset(s["projects"]), s["key"].rsplit("@", 1)[0]) not in by_advisory:
            text = f"upgrade {s['key']} in {names}; the same version is in use across projects"
        elif s["kind"] == "abandoned":
            new = replacement.get(s["key"])
            text = f"replace abandoned {s['key']}" + (f" with {new}" if new else "") + f" in {names}"
        elif s["kind"] == "major-behind":
            text = f"upgrade {s['key']} a major version in {names}"
        else:
            continue
        tips.append({"tier": "shared", "text": text})
    shared_abandoned = {s["key"] for s in shared if s["kind"] == "abandoned"}
    tips += [{"tier": "python", "text": t} for t in python]
    for a in audits:
        for entry in a.abandoned:
            name, new = split_abandoned(entry)
            if name not in shared_abandoned:
                tips.append({"tier": "abandoned", "text": f"replace abandoned {name}" + (f" with {new}" if new else "") + f" in {where(a)}"})
    order = ["lock-stale", "lock-sync", "unpinned", "major-behind", "validate"]
    shared_major = {s["key"] for s in shared if s["kind"] == "major-behind"}
    health = []
    for a in audits:
        for kind in order:
            items = [h for h in a.health if h.kind == kind and not (kind == "major-behind" and h.package in shared_major)]
            if kind == "validate":
                items = [h for h in items if h.severity == "warn"]
            if not items:
                continue
            if kind == "lock-stale":
                text = f"regenerate stale lock in {where(a)} ({items[0].package})"
            elif kind == "lock-sync":
                text = f"repair {len(items)} lockfile sync problems in {where(a)}"
            elif kind == "unpinned":
                text = f"pin {items[0].detail} in {where(a)}/{items[0].package}"
            elif kind == "major-behind":
                names = ", ".join(h.package for h in items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else "")
                text = f"review {len(items)} direct dependencies a major behind in {where(a)}: {names}"
            else:
                text = f"fix {len(items)} composer.json validation errors in {where(a)}"
            health.append((order.index(kind), text))
    tips += [{"tier": "health", "text": t} for _, t in sorted(health)]
    return tips[:limit]


# ----- report


def _detail_group(a: Audit, f: Finding) -> tuple:
    if a.manager == "composer":
        return ("composer", f.package)
    if a.manager == "npm":
        return ("npm-install", f.fix) if "@" in f.fix else ("npm-fix",) if f.fix else ("none",)
    return ("python", f.package)


def _detail_header(key: tuple, findings: list[Finding]) -> str:
    if key[0] == "composer":
        targets = [t for t in (fix_from_range(f.affected, f.installed) for f in findings) if t]
        return f"composer update {key[1]}" + (f" {fix_phrase(max(targets, key=padded))}" if targets else "")
    if key[0] == "npm-install":
        return f"npm install {key[1]}"
    if key[0] == "npm-fix":
        return "npm audit fix"
    if key[0] == "python":
        fix = next((f.fix.split(",")[0].strip() for f in findings if f.fix), "")
        return f"bump {key[1]} to {fix}" if fix else f"{key[1]}: no fixed version listed"
    return "no fix available"


def _tree(nodes: list, prefix: str = "") -> list[str]:
    """nodes: (label, children) pairs rendered with box-drawing branches."""
    lines = []
    for n, (label, children) in enumerate(nodes):
        last = n == len(nodes) - 1
        lines.append(f"{prefix}{'└─ ' if last else '├─ '}{label}")
        lines += _tree(children, prefix + ("   " if last else "│  "))
    return lines


LEVEL_TITLES = {"critical": "critical only", "high": "critical and high", "medium": "medium and above", "low": "all severities"}


def detail_tree(audits: list[Audit], level: str = "high") -> str:
    """Project > fix command > package and version > advisories; level is the lowest severity shown."""
    keep = (*SEVERITIES[:SEVERITIES.index(level) + 1], *(("unknown",) if level == "low" else ()))
    rank = lambda f: (SEVERITIES + ["unknown"]).index(f.severity) if f.severity in SEVERITIES + ["unknown"] else 9
    lines = [f"DETAILS ({LEVEL_TITLES[level]})"]
    order = sorted(audits, key=lambda a: (-a.counts["critical"], -a.counts["high"], a.project, a.path))
    for a in order:
        found = [f for f in a.findings if f.severity in keep]
        if not found:
            continue
        groups: dict[tuple, list] = {}
        for f in found:
            groups.setdefault(_detail_group(a, f), []).append(f)
        nodes = []
        for key, fs in sorted(groups.items(), key=lambda kv: (min(map(rank, kv[1])), kv[0])):
            packages: dict[str, list] = {}
            for f in fs:
                packages.setdefault(f"{f.package} {f.installed}".strip(), []).append(f)
            children = []
            for name, pf in sorted(packages.items()):
                vulns = [(f"{f.severity.upper()} {ident(f) or f.advisory or 'no id'} {f.title}" + (f"  {f.link}" if f.link else ""), []) for f in sorted(pf, key=rank)]
                children.append((name, vulns))
            nodes.append((_detail_header(key, fs), children))
        lines += ["", f"{a.project} ({a.manager}, {a.path})"] + _tree(nodes)
    if len(lines) == 1:
        lines.append("none")
    return "\n".join(lines)


def grouped_updates(audits: list[Audit], minimum: int = 3) -> list[dict]:
    """Composer vendors with critical or high findings in several packages of one project."""
    out = []
    for a in audits:
        if a.manager != "composer":
            continue
        vendors: dict[str, dict] = {}
        for f in a.findings:
            if f.severity in ("critical", "high") and "/" in f.package:
                v = vendors.setdefault(f.package.split("/")[0], {"packages": set(), "ids": set()})
                v["packages"].add(f.package)
                v["ids"].add(ident(f) or f.title)
        for vendor, v in sorted(vendors.items(), key=lambda kv: -len(kv[1]["packages"])):
            if len(v["packages"]) >= minimum:
                out.append({"project": where(a), "command": f'composer update "{vendor}/*"', "packages": len(v["packages"]), "advisories": len(v["ids"])})
    return out


def report(audits: list[Audit], show: int, detail: str | None = None) -> str:
    lines = []
    width = max([len(a.project) for a in audits] + [7])
    lines.append(f"{'PROJECT':<{width}}  {'MGR':<8} {'PATH':<18} CRIT HIGH  MED  LOW  STATUS")
    order = sorted(audits, key=lambda a: (-a.counts["critical"], -a.counts["high"], -a.counts["medium"], a.project))
    for a in order:
        c = a.counts
        unrated = sum(1 for f in a.findings if f.severity == "unknown")
        status = a.status + (f" ({a.note})" if a.note else "") + (f", {unrated} unrated" if unrated else "") + (f", {len(a.abandoned)} abandoned" if a.abandoned else "")
        lines.append(f"{a.project:<{width}}  {a.manager:<8} {a.path[:18]:<18} {c['critical']:>4} {c['high']:>4} {c['medium']:>4} {c['low']:>4}  {status}")
    serious = sorted(((a, f) for a in order for f in a.findings if f.severity in ("critical", "high")), key=lambda af: SEVERITIES.index(af[1].severity))
    if serious:
        lines += ["", "CRITICAL AND HIGH"]
        for a, f in serious[:show]:
            ver = f" {f.installed}" if f.installed else ""
            fix = f"  fix: {f.fix}" if f.fix else f"  affected: {f.affected}" if f.affected else ""
            lines.append(f"- {a.project} ({a.manager}) {f.package}{ver}: {f.severity.upper()} {f.cve or ''} {f.title}{fix}".replace("  ", " ").rstrip())
        if len(serious) > show:
            lines.append(f"... {len(serious) - show} more in the JSON report")
    unrated = [(a, f) for a in order for f in a.findings if f.severity == "unknown"]
    if unrated:
        lines += ["", "Python advisories (no severity from pip-audit)"]
        for a, f in unrated[:show]:
            fix = f"  fix: {f.fix}" if f.fix else ""
            lines.append(f"- {where(a)} ({a.manager}) {f.package} {f.installed}: {f.advisory} {f.cve} {f.title}{fix}".replace("  ", " ").rstrip())
        if len(unrated) > show:
            lines.append(f"... {len(unrated) - show} more in the JSON report")
    if detail:
        lines += ["", detail_tree(audits, detail)]
    warns = [(a, h) for a in order for h in a.health if h.severity == "warn" and h.kind != "abandoned"]
    infos = sum(1 for a in audits for h in a.health if h.severity == "info")
    if warns or infos:
        lines += ["", "HEALTH"]
        for a, h in warns[:show]:
            lines.append(f"- {where(a)} ({a.manager}) {h.kind}: {(h.package + ' ' if h.package else '')}{h.detail}".rstrip())
        if len(warns) > show:
            lines.append(f"... {len(warns) - show} more in the JSON report")
        if infos:
            lines.append(f"{infos} info notes (majors behind, unpinned requirements) in the JSON report")
    kinds = [a.source.split()[0] for a in audits]
    tally = ", ".join(f"{kinds.count(k)} {k}" for k in ("local", "github", "other") if k in kinds)
    lines += ["", f"{len(audits)} audits: {tally or 'nothing found'}."]
    shared = shared_issues(audits)
    if shared:
        lines += ["", "SHARED ISSUES"]
        lines += [f"- {shared_line(s)}" for s in shared[:show]]
        if len(shared) > show:
            lines.append(f"... {len(shared) - show} more in the JSON report")
    tips = suggestions(audits)
    if tips:
        lines += ["", "SUGGESTIONS"]
        lines += [f"{n}. {t['text']}" for n, t in enumerate(tips, 1)]
    vendor = grouped_updates(audits)
    if vendor:
        lines += ["", "VENDOR-WIDE"]
        lines += [f"- {g['command']} in {g['project']} covers {g['packages']} packages, {g['advisories']} advisories, within the composer.json constraints" for g in vendor]
    return "\n".join(lines)


def output_dir() -> Path:
    """<repo holding this skill>/tmp/project-security, whatever the cwd; ./project-security outside git."""
    here = Path(__file__).resolve().parent
    done = subprocess.run(["git", "-C", str(here), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    repo = done.stdout.strip() if done.returncode == 0 else ""
    out = Path(repo) / "tmp" / "project-security" if repo else Path.cwd().resolve() / "project-security"
    out.mkdir(parents=True, exist_ok=True)
    return out


def exit_code(audits: list[Audit]) -> int:
    """5 when an audit failed and nothing rated was found; unrated python advisories never count."""
    rated = any(f.severity in SEVERITIES for a in audits for f in a.findings)
    if any(a.status == "error" for a in audits) and not rated:
        return EXIT_ERROR
    return EXIT_FINDINGS if any(a.counts["critical"] or a.counts["high"] for a in audits) else EXIT_CLEAN


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="npm, composer and python audits, health checks and suggestions for local and registry projects")
    parser.add_argument("target", nargs="?", help="a path (., ./web, ~/src/app), a project name, or 'all' for every project")
    parser.add_argument("-A", "--all", action="store_true", help="every local clone and registry repo")
    parser.add_argument("--detail", action="store_true", help="tree of project > fix > package > advisories")
    parser.add_argument("--level", choices=SEVERITIES, help="lowest severity in the --detail tree, default high; implies --detail")
    parser.add_argument("--root", action="append", help="scan root for local clones; repeatable")
    parser.add_argument("--registry", default=os.environ.get("PROJECT_REGISTRY", DEFAULT_REGISTRY), help="registry CSV for remote repos")
    parser.add_argument("--local-only", action="store_true", help="skip registry repos")
    parser.add_argument("--remote-only", action="store_true", help="skip local clones")
    parser.add_argument("--project", action="append", help="limit to these repo or project names; repeatable")
    parser.add_argument("--depth", type=int, default=3, help="manifest search depth inside a repo")
    parser.add_argument("--show", type=int, default=30, help="critical and high findings to list")
    parser.add_argument("--no-health", action="store_true", help="skip the health layer")
    parser.add_argument("--json", help="report path; default <skills repo>/tmp/project-security/latest.json")
    args = parser.parse_args(argv)

    env_roots = os.environ.get("PROJECT_AUDIT_ROOTS")
    roots = args.root or (env_roots.split(":") if env_roots else DEFAULT_ROOTS)
    if args.target == "all":
        args.target, args.all = None, True
    if args.all and args.target:
        parser.error("give a target or --all, not both")
    if not args.all and not args.target:
        parser.error("give a target (., a path or a project name) or --all for every project")
    detail = (args.level or "high") if args.detail or args.level else None
    target = args.target
    is_path = bool(target) and (target.startswith((".", "/", "~")) or "/" in target)
    wanted = {p.lower() for p in args.project or []} | ({target.lower()} if target and not is_path else set())
    pick = (lambda name: not wanted or name.lower() in wanted)
    jobs = []
    seen_slugs = set()
    if is_path:
        where_to = Path(target).expanduser().resolve()
        if not where_to.is_dir():
            parser.error(f"not a directory: {target}")
        repos = [] if repo_root(where_to) else find_repos(where_to)
        jobs += [("local", r) for r in repos] or [("path", where_to)]
    if not args.remote_only and not is_path:
        for root in roots:
            for repo in find_repos(Path(root).expanduser()):
                slug = github_slug(remote_url(repo))
                if slug:
                    seen_slugs.add(slug)
                if pick(repo.name):
                    jobs.append(("local", repo))
    registry = Path(args.registry).expanduser()
    local_hit = bool(target) and not is_path and any(kind == "local" for kind, _ in jobs)
    if not args.local_only and not is_path and not local_hit and registry.is_file():
        for project, url in registry_repos(registry):
            slug = github_slug(url)
            if not pick(project) and not (slug and pick(slug.split("/")[1])):
                continue
            if not slug:
                jobs.append(("note", Audit(project, f"other {url}", "-", ".", "skipped", note="not on GitHub")))
            elif slug not in seen_slugs:
                seen_slugs.add(slug)
                jobs.append(("remote", (project, slug)))

    if target and not is_path and not jobs:
        parser.error(f"no local clone or registry project named {target}")
    health = not args.no_health

    def run(job):
        kind, item = job
        if kind == "local":
            return audit_local(item, args.depth, health)
        if kind == "path":
            return audit_path(item, args.depth, health)
        if kind == "remote":
            return audit_remote(*item, args.depth, health)
        return [item]

    with ThreadPoolExecutor(max_workers=4) as pool:
        audits = [a for batch in pool.map(run, jobs) for a in batch]
    print(report(audits, args.show, detail))
    path = Path(args.json) if args.json else output_dir() / "latest.json"
    document = {"audits": [asdict(a) for a in audits], "shared_issues": shared_issues(audits), "suggestions": suggestions(audits), "vendor_wide": grouped_updates(audits)}
    path.write_text(json.dumps(document, indent=2))
    print(f"JSON: {path}")
    return exit_code(audits)


if __name__ == "__main__":
    sys.exit(main())
