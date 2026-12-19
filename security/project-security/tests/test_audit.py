import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audit

NPM = {
    "vulnerabilities": {
        "proxy-addr": {"severity": "critical", "via": [{"title": "IP spoofing", "severity": "critical", "range": "<2.0.8", "url": "https://x/1"}], "fixAvailable": True},
        "send": {"severity": "moderate", "via": ["proxy-addr"], "fixAvailable": {"name": "express", "version": "5.0.0", "isSemVerMajor": True}},
        "vue": {"severity": "high", "via": [{"title": "XSS", "severity": "high", "range": "<3.5"}], "fixAvailable": {"name": "vue", "version": "3.5.1", "isSemVerMajor": False}},
    },
    "metadata": {"vulnerabilities": {"info": 0, "low": 1, "moderate": 2, "high": 1, "critical": 1, "total": 5}},
}

COMPOSER = {
    "advisories": {
        "mtdowling/jmespath.php": [{"title": "Code injection", "cve": "CVE-2026-54133", "severity": "critical", "affectedVersions": "<2.9.1", "link": "https://x/2"}],
        "guzzlehttp/guzzle": [{"title": "Host bypass", "cve": None, "severity": "high", "affectedVersions": "<7.15.2"}, {"title": "Cookie", "severity": "medium"}],
    },
    "abandoned": {"old/pkg": "new/pkg", "gone/pkg": None},
}


class Parse(unittest.TestCase):
    def test_npm_counts_and_direct_advisories(self):
        counts, findings = audit.parse_npm(NPM)
        self.assertEqual(counts, {"critical": 1, "high": 1, "medium": 2, "low": 1})
        self.assertEqual([f.package for f in findings], ["proxy-addr", "vue"])
        self.assertEqual(findings[1].fix, "vue@3.5.1")
        self.assertEqual(findings[0].fix, "npm audit fix")

    def test_composer_counts_versions_and_abandoned(self):
        counts, findings, gone = audit.parse_composer(COMPOSER, {"guzzlehttp/guzzle": "7.8.1"})
        self.assertEqual(counts, {"critical": 1, "high": 1, "medium": 1, "low": 0})
        self.assertEqual(findings[1].installed, "7.8.1")
        self.assertEqual(findings[0].cve, "CVE-2026-54133")
        self.assertEqual(gone, ["old/pkg (use new/pkg)", "gone/pkg"])

    def test_composer_abandoned_as_empty_list(self):
        self.assertEqual(audit.parse_composer({"advisories": [], "abandoned": []}, {})[2], [])


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def repo(self, rel):
        path = self.root / rel
        (path / ".git").mkdir(parents=True)
        return path

    def test_finds_repos_at_depth_two_and_skips_nested(self):
        a = self.repo("a")
        b = self.repo("group/b")
        self.repo("a/nested")
        self.repo("x/y/too-deep")
        self.assertEqual(audit.find_repos(self.root), [a, b])

    def test_manifests_skip_vendor_and_node_modules(self):
        r = self.repo("app")
        (r / "composer.json").write_text("{}")
        (r / "web").mkdir()
        (r / "web/package.json").write_text("{}")
        (r / "vendor/lib").mkdir(parents=True)
        (r / "vendor/lib/composer.json").write_text("{}")
        (r / "node_modules/x").mkdir(parents=True)
        (r / "node_modules/x/package.json").write_text("{}")
        self.assertEqual(audit.find_manifests(r), [r, r / "web"])

    def test_missing_lock_and_other_tools(self):
        d = self.root / "d"
        d.mkdir()
        (d / "package.json").write_text(json.dumps({"dependencies": {"a": "1"}}))
        (d / "composer.json").write_text("{}")
        found = {a.manager: a for a in audit.audit_dir("p", "local", d, ".")}
        self.assertEqual((found["npm"].status, found["composer"].status), ("no lock", "no lock"))
        (d / "yarn.lock").write_text("")
        self.assertEqual(audit.audit_dir("p", "local", d, ".")[0].note, "yarn lockfile; only npm locks are audited")

    def test_package_json_without_dependencies_is_ignored(self):
        d = self.root / "e"
        d.mkdir()
        (d / "package.json").write_text("{}")
        self.assertEqual(audit.audit_dir("p", "local", d, "."), [])


class Registry(unittest.TestCase):
    def test_slugs(self):
        self.assertEqual(audit.github_slug("git@github.com:Acme/My-App.git"), "acme/my-app")
        self.assertEqual(audit.github_slug("https://github.com/Acme/web.git"), "acme/web")
        self.assertIsNone(audit.github_slug("git@gitlab.example.edu:group/sub/x.git"))

    def test_rows_with_repos_only(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write("project name,id,git repo\nA,a,\nB,b,git@github.com:o/b.git\nC,c,(none: new project)\nD,d,https://gitlab.example.edu/x/y.git\n")
        self.addCleanup(Path(f.name).unlink)
        self.assertEqual(audit.registry_repos(Path(f.name)), [("b", "git@github.com:o/b.git"), ("d", "https://gitlab.example.edu/x/y.git")])


class Commands(unittest.TestCase):
    def test_audits_never_install_or_run_scripts(self):
        seen = []

        def fake(command, **kwargs):
            seen.append(command)
            return subprocess.CompletedProcess(command, 1, stdout="{}", stderr="")

        with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/x"):
            audit.audit_npm(audit.Audit("p", "local", "npm", "."), Path("."))
            audit.audit_composer(audit.Audit("p", "local", "composer", "."), Path("."))
        self.assertIn("--package-lock-only", seen[0])
        self.assertIn("--ignore-scripts", seen[0])
        self.assertTrue({"--locked", "--no-plugins", "--no-scripts"} <= set(seen[1]))

    def test_empty_composer_lock_is_not_an_error(self):
        done = subprocess.CompletedProcess([], 0, stdout="No packages - skipping audit.", stderr="No packages - skipping audit.")
        with mock.patch.object(audit.subprocess, "run", return_value=done), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/composer"):
            result = audit.audit_composer(audit.Audit("p", "local", "composer", "."), Path("."))
        self.assertEqual((result.status, result.note), ("ok", "no packages in the lockfile"))



UV_LOCK = """
version = 1

[[package]]
name = "requests"
version = "2.31.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "local-lib"
version = "0.1.0"
source = { path = "../local-lib" }

[[package]]
name = "gitdep"
version = "1.0.0"
source = { git = "https://github.com/o/gitdep?rev=abc#abc" }

[[package]]
name = "myself"
version = "0.2.0"
source = { editable = "." }

[[package]]
name = "virt"
version = "0.0.1"
source = { virtual = "." }
"""

REQS = """
# comment
requests==2.31.0  # trailing
Django[argon2]==4.2.1 ; python_version >= "3.9" \\
    --hash=sha256:abc
numpy>=1.20
flask
-e .
-r other.txt
-c constraints.txt
git+https://github.com/o/x.git#egg=x
./local/pkg
foo @ https://example.com/foo.whl
wild==1.*
"""

PIP_AUDIT = {
    "dependencies": [
        {"name": "requests", "version": "2.31.0", "vulns": [
            {"id": "PYSEC-2023-74", "fix_versions": ["2.32.0"], "aliases": ["CVE-2024-35195", "GHSA-9wx4-h78v-vm56"], "description": "Session verify bypass.\nSecond line."}]},
        {"name": "django", "version": "4.2.1", "vulns": []},
        {"name": "odd", "skip_reason": "not on PyPI"},
    ],
    "fixes": [],
}


def completed(stdout="{}", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)


class Python(unittest.TestCase):
    def test_uv_lock_keeps_registry_packages_only(self):
        self.assertEqual(audit.parse_uv_lock(UV_LOCK), (["requests==2.31.0"], []))

    def test_requirements_pin_filtering(self):
        pins, unpinned = audit.parse_requirements(REQS)
        self.assertEqual(pins, ["requests==2.31.0", "Django==4.2.1"])
        self.assertEqual(unpinned, 3)

    def test_pip_audit_missing_is_skipped(self):
        a = audit.Audit("p", "local", "pip", ".")
        with mock.patch.object(audit.shutil, "which", return_value=None):
            audit.run_pip_audit(a, ["requests==2.31.0"])
        self.assertEqual((a.status, a.note), ("skipped", "pip-audit not installed (pipx install pip-audit)"))

    def test_pip_audit_maps_findings_without_severity_and_never_resolves(self):
        seen = []

        def fake(command, **kwargs):
            seen.append(command)
            return completed(json.dumps(PIP_AUDIT), 1)

        a = audit.Audit("p", "local", "pip", ".")
        with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/pip-audit"):
            audit.run_pip_audit(a, ["requests==2.31.0"])
        self.assertTrue({"--no-deps", "--disable-pip", "-r"} <= set(seen[0]))
        self.assertEqual(sum(a.counts.values()), 0)
        f = a.findings[0]
        self.assertEqual((f.package, f.severity, f.installed, f.fix, f.cve, f.advisory), ("requests", "unknown", "2.31.0", "2.32.0", "CVE-2024-35195", "PYSEC-2023-74"))
        self.assertEqual(f.title, "Session verify bypass.")

    def test_python_dirs_and_skipped_venvs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "a/pyproject.toml").write_text("[project]\nname='a'\n")
            (root / "b").mkdir()
            (root / "b/requirements-dev.txt").write_text("flask\n")
            (root / ".git").mkdir()
            (root / "b/.venv/lib").mkdir(parents=True)
            (root / "venv/x").mkdir(parents=True)
            (root / "venv/x/requirements.txt").write_text("a==1\n")
            self.assertEqual(audit.find_manifests(root), [root / "a", root / "b"])
            (found,) = audit.audit_dir("p", "local", root / "a", "a")
            self.assertEqual((found.manager, found.status), ("python", "no lock"))
            with mock.patch.object(audit.shutil, "which", return_value=None):
                (found,) = audit.audit_dir("p", "local", root / "b", "b")
            self.assertEqual((found.manager, found.status), ("pip", "skipped"))


COMPOSER_VALIDATE = """./composer.json is invalid, the following errors/warnings were found:
# General errors
- name : Does not match the regex pattern
# Lock file errors
- The lock file is not up to date with the latest changes in composer.json, it is recommended that you run `composer update`.
# General warnings
- No license specified
"""

COMPOSER_OUTDATED = {"locked": [
    {"name": "guzzlehttp/guzzle", "version": "6.5.8", "latest": "7.9.2", "latest-status": "update-possible"},
    {"name": "old/pkg", "version": "1.0.0", "latest": "2.0.0", "abandoned": True},
]}

NPM_LS = {"problems": ["missing: left-pad@^1.3.0, required by app@1.0.0", "invalid: vue@2.0.0 /x/node_modules/vue", "extraneous: @scope/stray@1.0.0 /x/node_modules/@scope/stray"]}


class Health(unittest.TestCase):
    def test_composer_validate_parsing(self):
        issues = audit.parse_composer_validate(COMPOSER_VALIDATE)
        got = [(i.kind, i.severity) for i in issues]
        self.assertEqual(got, [("validate", "warn"), ("lock-stale", "warn"), ("validate", "info")])

    def test_composer_outdated_parsing(self):
        issues = audit.parse_composer_outdated(COMPOSER_OUTDATED)
        self.assertEqual([(i.kind, i.package, i.detail) for i in issues], [
            ("major-behind", "guzzlehttp/guzzle", "6.5.8 -> 7.9.2"), ("major-behind", "old/pkg", "1.0.0 -> 2.0.0")])

    def test_npm_ls_problems(self):
        issues = audit.parse_npm_ls(NPM_LS)
        self.assertEqual([(i.kind, i.package) for i in issues], [("lock-sync", "left-pad"), ("lock-sync", "vue"), ("lock-sync", "@scope/stray")])
        self.assertTrue(issues[0].detail.startswith("missing:"))

    def test_npm_majors_use_lock_version_and_cap_lookups(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "package.json").write_text(json.dumps({"dependencies": {"vue": "^2.0.0", "lodash": "^4", "zzz": "^1"}}))
            (d / "package-lock.json").write_text(json.dumps({"packages": {"node_modules/vue": {"version": "2.7.0"}, "node_modules/lodash": {"version": "4.17.21"}}}))
            seen = []

            def fake(command, **kwargs):
                seen.append(command)
                if command[1] == "outdated":
                    return completed(json.dumps({"vue": {"wanted": "2.7.16", "latest": "3.5.0"}, "lodash": {"current": "4.17.21", "latest": "4.17.21"}}), 1)
                return completed("{}", 0)

            with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/npm"), mock.patch.object(audit, "LOOKUP_CAP", 2):
                issues = audit.health_npm(d)
        outdated = next(c for c in seen if c[1] == "outdated")
        self.assertEqual(outdated[-2:], ["vue", "lodash"])
        self.assertEqual([(i.kind, i.package, i.detail) for i in issues if i.kind == "major-behind"], [("major-behind", "vue", "2.7.0 -> 3.5.0")])
        self.assertTrue(any(i.kind == "capped" and "2 of 3" in i.detail for i in issues))
        self.assertEqual(outdated[-3], "--")
        self.assertIn("--ignore-scripts", outdated)
        self.assertIn("--ignore-scripts", next(c for c in seen if c[1] == "ls"))

    def test_python_health_unpinned_only_without_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            kinds = [i.kind for i in audit.health_python(Path(tmp), unpinned=4)]
            self.assertEqual(kinds, ["unpinned"])

    def test_no_health_flag_skips_health_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "app"
            (repo / ".git").mkdir(parents=True)
            (repo / "composer.json").write_text("{}")
            (repo / "composer.lock").write_text("{}")
            seen = []

            def fake(command, **kwargs):
                seen.append(command)
                return completed("{}", 1)

            for flag, expect in (([], True), (["--no-health"], False)):
                seen.clear()
                out = Path(tmp) / "out.json"
                with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/composer"), contextlib.redirect_stdout(io.StringIO()):
                    audit.main(["--all", "--local-only", "--root", tmp, "--json", str(out)] + flag)
                self.assertEqual(any("validate" in c for c in seen), expect)
                self.assertEqual(set(json.loads(out.read_text())), {"audits", "shared_issues", "suggestions", "vendor_wide"})


def mk(project, manager="composer", findings=(), abandoned=(), health=(), path="."):
    return audit.Audit(project, "local", manager, path, findings=list(findings), abandoned=list(abandoned), health=list(health))


def vuln(package, severity="high", installed="7.9.1", cve="CVE-1", affected="<7.9.2", **kw):
    return audit.Finding(package=package, severity=severity, title="t", cve=cve, installed=installed, affected=affected, **kw)


class Shared(unittest.TestCase):
    def audits(self):
        major = audit.HealthIssue("major-behind", "vue", "2.7.0 -> 3.5.0", "info")
        return [
            mk("api", findings=[vuln("guzzlehttp/guzzle")], abandoned=["old/pkg (use new/pkg)"], health=[major]),
            mk("shop", findings=[vuln("guzzlehttp/guzzle")], abandoned=["old/pkg (use new/pkg)"], health=[major]),
            mk("solo", findings=[vuln("other/pkg", cve="CVE-9", installed="1.0.0")], abandoned=["lonely/pkg"]),
        ]

    def test_shared_issue_grouping(self):
        got = {(s["kind"], s["key"]): s["projects"] for s in audit.shared_issues(self.audits())}
        self.assertEqual(got, {
            ("advisory", "guzzlehttp/guzzle"): ["api", "shop"],
            ("abandoned", "old/pkg"): ["api", "shop"],
            ("major-behind", "vue"): ["api", "shop"],
        })

    def test_suggestions_are_ranked_and_capped(self):
        audits = self.audits()
        audits.append(mk("pyapp", manager="pip", path="scripts", health=[audit.HealthIssue("unpinned", "requirements.txt", "5 unpinned requirements", "info")]))
        audits.append(mk("stale", manager="uv", health=[audit.HealthIssue("lock-stale", "uv.lock", "older than pyproject.toml", "warn")]))
        tips = audit.suggestions(audits)
        tiers = [t["tier"] for t in tips]
        self.assertEqual(tiers, sorted(tiers, key=["critical", "shared", "python", "abandoned", "health"].index))
        self.assertEqual(tiers[0], "critical")
        self.assertIn("composer update guzzlehttp/guzzle to 7.9.2 in api, shop (fixes CVE-1, patch level)", tips[0]["text"])
        text = "\n".join(t["text"] for t in tips)
        self.assertIn("replace abandoned old/pkg with new/pkg", text)
        self.assertIn("replace abandoned lonely/pkg in solo", text)
        self.assertNotIn("lonely/pkg with", text)
        self.assertIn("pin 5 unpinned requirements in pyapp/scripts", text)
        self.assertIn("regenerate stale lock in stale", text)
        self.assertLessEqual(len(audit.suggestions(audits, limit=3)), 3)


def pip_audit_fake(seen, files=None):
    """Fake subprocess.run that records pip-audit commands and the requirements text."""
    def fake(command, **kwargs):
        seen.append(command)
        if files is not None and "-r" in command:
            req = Path(command[command.index("-r") + 1])
            files.append((req, req.read_text()))
        return completed(json.dumps({"dependencies": [], "fixes": []}), 0)
    return fake


def canon_names(text):
    return [audit.canon(line.split("==")[0]) for line in text.split()]


UV_DUPES = """
version = 1

[[package]]
name = "requests"
version = "2.31.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "requests"
version = "2.32.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "Foo_Bar"
version = "1.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "foo.bar"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
"""


class PythonSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def run_python(self, files=None):
        seen = []
        with mock.patch.object(audit.subprocess, "run", side_effect=pip_audit_fake(seen, files)), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/pip-audit"):
            return audit.audit_python("p", "local", self.path, ".", None, False), seen

    def test_canonical_names_pep503(self):
        self.assertEqual(audit.canon("Foo_Bar.baz--Q"), "foo-bar-baz-q")

    def test_duplicate_pins_split_across_files_and_cleaned_up(self):
        (self.path / "uv.lock").write_text(UV_DUPES)
        files = []
        results, seen = self.run_python(files)
        self.assertEqual(len(seen), 2)
        lines = []
        for req, text in files:
            names = canon_names(text)
            self.assertEqual(len(names), len(set(names)))
            lines += text.split()
            self.assertFalse(req.exists())
        self.assertEqual(sorted(lines), ["foo-bar==1.0", "requests==2.31.0", "requests==2.32.0"])
        self.assertEqual(results[0].status, "ok")

    def test_split_pins_merges_findings_from_every_file(self):
        (self.path / "uv.lock").write_text(UV_DUPES)

        def fake(command, **kwargs):
            text = Path(command[command.index("-r") + 1]).read_text()
            vulns = [{"id": "PYSEC-1", "fix_versions": ["2.32.0"]}] if "requests==2.31.0" in text else []
            return completed(json.dumps({"dependencies": [{"name": "requests", "version": "2.31.0", "vulns": vulns}]}), 1)

        with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/pip-audit"):
            (result,) = audit.audit_python("p", "local", self.path, ".", None, False)
        self.assertEqual([f.advisory for f in result.findings], ["PYSEC-1"])

    def test_uv_lock_injection_names_dropped_and_counted(self):
        text = UV_LOCK + """
[[package]]
name = "evil\\n-r /etc/passwd"
version = "1.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "okname"
version = "1.0\\n--index-url http://x"
source = { registry = "https://pypi.org/simple" }
"""
        pins, notes = audit.parse_uv_lock(text)
        self.assertEqual(pins, ["requests==2.31.0"])
        self.assertEqual(notes, ["invalid entries dropped: 2"])
        (self.path / "uv.lock").write_text(text)
        files = []
        (result,) = self.run_python(files)[0]
        self.assertNotIn("passwd", files[0][1])
        self.assertIn("invalid entries dropped: 2", result.note)

    def test_requirements_validated_before_writing(self):
        files = []
        a = audit.Audit("p", "local", "pip", ".")
        with mock.patch.object(audit.subprocess, "run", side_effect=pip_audit_fake([], files)), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/pip-audit"):
            audit.run_pip_audit(a, ["requests==2.31.0", "x\n-r /etc/passwd==1", "y==1\n--foo"])
        self.assertEqual(files[0][1], "requests==2.31.0\n")
        self.assertIn("invalid entries dropped: 2", a.note)

    def test_uv_lock_pypi_host_must_match_exactly(self):
        text = """
[[package]]
name = "a"
version = "1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "b"
version = "1"
source = { registry = "https://files.pythonhosted.org/simple" }

[[package]]
name = "c"
version = "1"
source = { registry = "https://pypi.org.evil.example/simple" }

[[package]]
name = "d"
version = "1"
source = { registry = "https://internal.example/pypi.org/simple" }
"""
        pins, notes = audit.parse_uv_lock(text)
        self.assertEqual(pins, ["a==1", "b==1"])
        self.assertEqual(notes, ["non-PyPI packages skipped: 2"])

    def test_uv_lock_directory_and_url_sources_skipped(self):
        text = """
[[package]]
name = "localdir"
version = "0.1"
source = { directory = "../localdir" }

[[package]]
name = "wheel-url"
version = "1.0"
source = { url = "https://example.com/wheel-url-1.0.whl" }

[[package]]
name = "requests"
version = "2.31.0"
source = { registry = "https://pypi.org/simple" }
"""
        self.assertEqual(audit.parse_uv_lock(text)[0], ["requests==2.31.0"])


def write_stale_case(path, pyproject_deps, requires_dist, extra=""):
    (path / "pyproject.toml").write_text(f'[project]\nname = "app"\nversion = "0.1"\ndependencies = {json.dumps(pyproject_deps)}\n')
    dist = ", ".join(requires_dist)
    (path / "uv.lock").write_text(f"""version = 1

[[package]]
name = "app"
version = "0.1"
source = {{ virtual = "." }}

[package.metadata]
requires-dist = [{dist}]

[[package]]
name = "requests"
version = "2.31.0"
source = {{ registry = "https://pypi.org/simple" }}
""")


class StaleLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def check(self):
        with mock.patch.object(audit.subprocess, "run", side_effect=AssertionError("no subprocess")):
            return audit.health_python(self.path, unpinned=0)

    def test_in_sync_is_quiet_even_with_mtime_skew(self):
        write_stale_case(self.path, ["requests>=2", "Flask_Login[x]>=1 ; python_version > '3'"], ['{ name = "requests", specifier = ">=2" }', '{ name = "flask-login", specifier = ">=1" }', '{ name = "pytest", marker = "extra == \'dev\'" }'])
        os.utime(self.path / "uv.lock", (1000, 1000))
        os.utime(self.path / "pyproject.toml", (2000, 2000))
        self.assertEqual(self.check(), [])

    def test_pyproject_dependency_missing_from_lock(self):
        write_stale_case(self.path, ["requests", "numpy>=1.2"], ['{ name = "requests" }'])
        (issue,) = self.check()
        self.assertEqual((issue.kind, issue.severity, issue.package), ("lock-stale", "warn", "uv.lock"))
        self.assertEqual(issue.detail, "lock may be stale: numpy in pyproject not in uv.lock")

    def test_lock_dependency_missing_from_pyproject(self):
        write_stale_case(self.path, ["requests"], ['{ name = "requests" }', '{ name = "pandas" }'])
        (issue,) = self.check()
        self.assertEqual(issue.detail, "lock may be stale: pandas in uv.lock not in pyproject")

    def test_works_for_remote_style_temp_dirs_and_skips_without_root(self):
        (self.path / "pyproject.toml").write_text('[project]\nname = "app"\ndependencies = ["numpy"]\n')
        (self.path / "uv.lock").write_text('version = 1\n\n[[package]]\nname = "requests"\nversion = "1"\nsource = { registry = "https://pypi.org/simple" }\n')
        self.assertEqual(self.check(), [])


class NpmInput(unittest.TestCase):
    def test_names_and_specs_filtered(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            deps = {"-g": "1", "--prefix=/x": "1", "ok": "^1", "UPPER": "1", "gitdep": "git+https://x/y.git", "gh": "user/repo", "@s/p": "^1",
                    "alias": "npm:other@1", "web": "http://x/a.tgz", "ghs": "github:o/r", "loc": "file:../x", "lnk": "link:../y", "sec": "https://x"}
            (d / "package.json").write_text(json.dumps({"dependencies": deps}))
            self.assertEqual(audit.npm_direct(d), ["ok", "@s/p"])

    def test_dash_name_never_reaches_npm(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "package.json").write_text(json.dumps({"dependencies": {"-g": "1", "ok": "1"}}))
            seen = []

            def fake(command, **kwargs):
                seen.append(command)
                return completed("{}", 0)

            with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/npm"):
                audit.health_npm(d)
        outdated = next(c for c in seen if c[1] == "outdated")
        self.assertEqual(outdated[-2:], ["--", "ok"])
        self.assertNotIn("-g", outdated)


class ComposerHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def health(self, repositories, remote=False):
        manifest = {"require": {}}
        if repositories is not None:
            manifest["repositories"] = repositories
        (self.path / "composer.json").write_text(json.dumps(manifest))
        seen = []

        def fake(command, **kwargs):
            seen.append(command)
            return completed(json.dumps({"locked": []}), 0)

        with mock.patch.object(audit.subprocess, "run", side_effect=fake), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/composer"):
            issues = audit.health_composer(self.path, remote)
        return issues, any(c[1] == "outdated" for c in seen)

    def test_custom_repository_types_skip_outdated(self):
        for repos in ([{"type": "vcs", "url": "x"}], [{"type": "path", "url": "../x"}], {"private": {"type": "git", "url": "x"}},
                      [{"type": "artifact", "url": "a"}], [{"type": "pear", "url": "p"}]):
            issues, ran = self.health(repos)
            self.assertFalse(ran, repos)
            self.assertEqual([(i.kind, i.detail) for i in issues if i.kind == "skipped"], [("skipped", "skipped: custom repositories")])

    def test_plain_manifest_runs_outdated(self):
        for repos in (None, [{"packagist.org": False}], [{"type": "composer", "url": "https://repo.example"}]):
            issues, ran = self.health(repos)
            self.assertTrue(ran, repos)
            self.assertEqual(issues, [])

    def test_remote_always_skips_outdated(self):
        issues, ran = self.health(None, remote=True)
        self.assertFalse(ran)
        self.assertTrue(any(i.kind == "skipped" for i in issues))

    def test_audit_dir_marks_remote(self):
        (self.path / "composer.json").write_text("{}")
        (self.path / "composer.lock").write_text("{}")
        seen = []
        with mock.patch.object(audit.subprocess, "run", side_effect=lambda c, **k: seen.append(c) or completed("{}", 1)), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/composer"):
            audit.audit_dir("p", "github o/p", self.path, ".", None, True, remote=True)
        self.assertTrue(any(c[1] == "validate" for c in seen))
        self.assertFalse(any(c[1] == "outdated" for c in seen))

    def test_empty_outdated_result_is_no_issues(self):
        self.assertEqual(audit.parse_composer_outdated({"locked": []}), [])


class RemoteFetch(unittest.TestCase):
    def test_base64_small_file_single_call(self):
        calls = []
        body = {"encoding": "base64", "content": base64_text(b"hello"), "size": 5}
        with mock.patch.object(audit.subprocess, "run", side_effect=lambda c, **k: calls.append(c) or completed(json.dumps(body))):
            self.assertEqual(audit.gh_raw("o/r", "composer.lock"), b"hello")
        self.assertEqual(len(calls), 1)

    def test_large_file_refetched_raw(self):
        calls = []

        def fake(command, **kwargs):
            calls.append(command)
            if "Accept: application/vnd.github.raw" in command:
                return subprocess.CompletedProcess(command, 0, stdout=b"big file", stderr=b"")
            return completed(json.dumps({"encoding": "none", "content": "", "size": 2000000}))

        with mock.patch.object(audit.subprocess, "run", side_effect=fake):
            self.assertEqual(audit.gh_raw("o/r", "package-lock.json"), b"big file")
        self.assertEqual(len(calls), 2)
        self.assertIn("-H", calls[1])

    def test_empty_base64_with_size_refetched(self):
        def fake(command, **kwargs):
            if "-H" in command:
                return subprocess.CompletedProcess(command, 0, stdout=b"data", stderr=b"")
            return completed(json.dumps({"encoding": "base64", "content": "", "size": 4}))

        with mock.patch.object(audit.subprocess, "run", side_effect=fake):
            self.assertEqual(audit.gh_raw("o/r", "x"), b"data")

    def test_directory_listing_is_none(self):
        with mock.patch.object(audit.subprocess, "run", return_value=completed("[]")):
            self.assertIsNone(audit.gh_raw("o/r", "dir"))


def base64_text(data):
    import base64
    return base64.b64encode(data).decode()


class Ranges(unittest.TestCase):
    def test_multi_branch_ranges_pick_matching_clause(self):
        affected = ">=6.0,<6.5.1|>=7.0,<7.9.2"
        self.assertEqual(audit.fix_from_range(affected, "7.9.1"), "7.9.2")
        self.assertEqual(audit.fix_from_range(affected, "6.2.0"), "6.5.1")
        self.assertEqual(audit.fix_from_range(affected, "8.0.0"), "")
        self.assertEqual(audit.fix_from_range(">=1.0,<1.5 || >=2.0,<2.3", "2.1.0"), "2.3")
        self.assertEqual(audit.fix_from_range("<7.9.2", "7.9.1"), "7.9.2")
        self.assertEqual(audit.fix_from_range(">=1.0,<1.2|>=2.0,<2.3", "1.5.0"), "")
        self.assertEqual(audit.fix_from_range(">=1.0,<2.5|>=1.4,<1.6", "1.5.0"), "1.6")


class Tips(unittest.TestCase):
    def test_same_project_set_keeps_advisory_only(self):
        f = lambda: audit.Finding(package="lodash", severity="medium", title="t", cve="CVE-5", installed="4.17.0")
        tips = audit.suggestions([mk("a", "npm", [f()]), mk("b", "npm", [f()])])
        text = [t["text"] for t in tips]
        self.assertEqual(len(text), 1)
        self.assertTrue(text[0].startswith("fix lodash once (1 advisory)"))

    def test_python_packages_count_as_covered(self):
        f = lambda: audit.Finding(package="requests", severity="unknown", title="t", installed="2.31.0", fix="2.32.0", advisory="PYSEC-1")
        tips = audit.suggestions([mk("a", "pip", [f()]), mk("b", "pip", [f()])])
        self.assertEqual([t["tier"] for t in tips], ["python"])

    def test_bump_level_uses_lowest_installed_in_group(self):
        audits = [mk("a", findings=[vuln("guzzlehttp/guzzle", installed="7.9.1")]), mk("b", findings=[vuln("guzzlehttp/guzzle", installed="6.5.0")])]
        (tip, *_) = audit.suggestions(audits)
        self.assertIn(", major)", tip["text"])


class ExitCode(unittest.TestCase):
    def test_unknown_only_never_yields_findings_code(self):
        unknown = audit.Finding(package="requests", severity="unknown", title="t")
        self.assertEqual(audit.exit_code([mk("a", "pip", [unknown])]), audit.EXIT_CLEAN)

    def test_errors_with_only_unknown_python_findings_is_error(self):
        unknown = audit.Finding(package="requests", severity="unknown", title="t")
        npm = audit.Audit("a", "local", "npm", ".", status="error")
        composer = audit.Audit("a", "local", "composer", ".", status="error")
        self.assertEqual(audit.exit_code([npm, composer, mk("a", "pip", [unknown])]), audit.EXIT_ERROR)

    def test_rated_findings_win_over_errors(self):
        a = mk("a", "npm", [vuln("x", "high")])
        a.counts["high"] = 1
        self.assertEqual(audit.exit_code([a, audit.Audit("b", "local", "npm", ".", status="error")]), audit.EXIT_FINDINGS)


if __name__ == "__main__":
    unittest.main()


NPM_AUDIT = {
    "metadata": {"vulnerabilities": {"critical": 1}},
    "vulnerabilities": {
        "vite": {
            "severity": "critical", "nodes": ["node_modules/vite", "node_modules/vitest/node_modules/vite"],
            "via": [{"severity": "critical", "title": "rce", "range": "<6.0.0", "url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc"}],
            "fixAvailable": {"name": "vite", "version": "8.4.4", "isSemVerMajor": True},
        },
    },
}
NPM_LOCK = {"packages": {"": {}, "node_modules/vite": {"version": "5.4.21"}, "node_modules/vitest/node_modules/vite": {"version": "4.5.0"}}}


class NpmInstalled(unittest.TestCase):
    def test_versions_from_audit_nodes(self):
        versions = {"node_modules/vite": "5.4.21", "node_modules/vitest/node_modules/vite": "4.5.0"}
        _, findings = audit.parse_npm(NPM_AUDIT, versions)
        self.assertEqual(findings[0].installed, "4.5.0, 5.4.21")

    def test_versions_default_empty(self):
        _, findings = audit.parse_npm(NPM_AUDIT)
        self.assertEqual(findings[0].installed, "")

    def test_audit_npm_reads_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package-lock.json").write_text(json.dumps(NPM_LOCK))
            with mock.patch.object(audit.subprocess, "run", return_value=completed(json.dumps(NPM_AUDIT), 1)), mock.patch.object(audit.shutil, "which", return_value="/usr/bin/npm"):
                result = audit.audit_npm(audit.Audit("p", "local", "npm", "."), Path(tmp))
        self.assertEqual(result.findings[0].installed, "4.5.0, 5.4.21")


class SharedByPackage(unittest.TestCase):
    def audits(self):
        two = [vuln("guzzlehttp/guzzle", cve="CVE-1"), vuln("guzzlehttp/guzzle", cve="CVE-2")]
        return [
            mk("api", findings=two),
            mk("shop", findings=two),
            mk("solo", findings=[vuln("guzzlehttp/guzzle", cve="CVE-3")]),
            mk("third", findings=[vuln("symfony/yaml", cve="CVE-4", installed="6.4.1")]),
            mk("fourth", findings=[vuln("symfony/yaml", cve="CVE-4", installed="6.4.1")]),
        ]

    def test_advisories_fold_by_package(self):
        shared = audit.shared_issues(self.audits())
        adv = {s["key"]: (s["projects"], s["advisories"]) for s in shared if s["kind"] == "advisory"}
        self.assertEqual(adv, {
            "guzzlehttp/guzzle": (["api", "shop"], ["CVE-1", "CVE-2"]),
            "symfony/yaml": (["fourth", "third"], ["CVE-4"]),
        })

    def test_package_version_dropped_when_advisory_covers_it(self):
        kinds = {(s["kind"], s["key"]) for s in audit.shared_issues(self.audits())}
        self.assertNotIn(("package", "guzzlehttp/guzzle@7.9.1"), kinds)
        self.assertNotIn(("package", "symfony/yaml@6.4.1"), kinds)

    def test_package_version_kept_without_advisory(self):
        nocve = [vuln("x/y", cve="", installed="1.0")]
        kinds = {(s["kind"], s["key"]) for s in audit.shared_issues([mk("a", findings=nocve), mk("b", findings=nocve)])}
        self.assertIn(("package", "x/y@1.0"), kinds)

    def test_report_line_names_package(self):
        text = audit.report(self.audits(), 30)
        self.assertIn("- guzzlehttp/guzzle: api, shop (2 advisories: CVE-1, CVE-2)", text)
        self.assertIn("- symfony/yaml: fourth, third (1 advisory: CVE-4)", text)

    def test_many_advisories_counted_not_listed(self):
        many = [vuln("symfony/serializer", cve=f"CVE-{n}") for n in range(5)]
        text = audit.report([mk("a", findings=many), mk("b", findings=many)], 30)
        self.assertIn("- symfony/serializer: a, b (5 advisories)", text)

    def test_suggestion_names_package_once(self):
        audits = [mk("a", "composer", [vuln("p/q", severity="medium", cve="CVE-7")]), mk("b", "composer", [vuln("p/q", severity="medium", cve="CVE-7")])]
        text = "\n".join(t["text"] for t in audit.suggestions(audits))
        self.assertIn("fix p/q once (1 advisory); it affects a, b", text)


class OutputDir(unittest.TestCase):
    def test_report_goes_to_skills_tmp_regardless_of_cwd(self):
        root = Path(subprocess.run(["git", "-C", str(Path(audit.__file__).resolve().parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip())
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            os.chdir(tmp)
            try:
                got = audit.output_dir()
            finally:
                os.chdir(old)
        self.assertEqual(got, root / "tmp" / "project-security")

    def test_fallback_outside_git(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(audit.subprocess, "run", return_value=completed("", 128)):
            old = os.getcwd()
            os.chdir(tmp)
            try:
                got = audit.output_dir()
            finally:
                os.chdir(old)
            self.assertEqual(got, Path(tmp).resolve() / "project-security")


def npm_vuln(package, fix, adv, severity="critical"):
    return audit.Finding(package=package, severity=severity, title="t", fix=fix, advisory=adv)


class TipDedupe(unittest.TestCase):
    def texts(self, audits):
        return [t["text"] for t in audit.suggestions(audits) if t["tier"] == "critical"]

    def test_npm_same_install_command_is_one_tip(self):
        fix = "vitest@5.1.2 (major)"
        a = mk("enm", "npm", [npm_vuln("tinypool", fix, "GHSA-1"), npm_vuln("vite", fix, "GHSA-2"), npm_vuln("vitest", fix, "GHSA-3", "high")])
        self.assertEqual(self.texts([a]), ["npm install vitest@5.1.2 in enm (tinypool, vite, vitest: fixes GHSA-1, GHSA-2, GHSA-3, major)"])

    def test_npm_single_package_keeps_short_form(self):
        a = mk("crm", "npm", [npm_vuln("vite", "vite@8.4.4 (major)", "GHSA-2")])
        self.assertEqual(self.texts([a]), ["npm install vite@8.4.4 in crm (fixes GHSA-2, major)"])

    def test_npm_many_advisories_counted(self):
        fix = "vitest@5.1.2 (major)"
        a = mk("enm", "npm", [npm_vuln("vite", fix, f"GHSA-{n}") for n in range(5)])
        self.assertEqual(self.texts([a]), ["npm install vitest@5.1.2 in enm (fixes 5 advisories, major)"])

    def test_npm_audit_fix_is_one_tip_per_project(self):
        a = mk("crm", "npm", [npm_vuln("ws", "npm audit fix", "GHSA-w", "high"), npm_vuln("nanoid", "npm audit fix", "GHSA-n", "high")])
        b = mk("enm", "npm", [npm_vuln("ws", "npm audit fix", "GHSA-w", "high")])
        self.assertEqual(sorted(self.texts([a, b])), [
            "npm audit fix in crm (for nanoid, ws, fixes GHSA-w, GHSA-n)",
            "npm audit fix in enm (for ws, fixes GHSA-w)",
        ])

    def test_composer_takes_highest_target(self):
        f1 = vuln("guzzlehttp/guzzle", installed="7.8.1", cve="CVE-A", affected="<7.15.2")
        f2 = vuln("guzzlehttp/guzzle", installed="7.8.1", cve="CVE-B", affected=">=7.0.0,<7.19.1|>=8.0.0,<8.8.1")
        self.assertEqual(self.texts([mk("sc", findings=[f1, f2]), mk("ht", findings=[f1, f2])]),
                         ["composer update guzzlehttp/guzzle to 7.19.1 in sc, ht (fixes CVE-A, CVE-B, minor)"])

    def test_composer_unknown_fix_noted(self):
        f1 = vuln("a/b", installed="1.0.0", cve="CVE-A", affected="<1.2.0")
        f2 = vuln("a/b", installed="1.0.0", cve="CVE-B", affected="*")
        self.assertEqual(self.texts([mk("p", findings=[f1, f2])]),
                         ["composer update a/b to 1.2.0 in p (fixes CVE-A, CVE-B, minor; no fixed version known for CVE-B)"])

    def test_no_duplicate_tip_texts(self):
        fix = "vitest@5.1.2 (major)"
        a = mk("enm", "npm", [npm_vuln("tinypool", fix, "GHSA-1"), npm_vuln("vite", fix, "GHSA-2")])
        g = [vuln("guzzlehttp/guzzle", installed="7.8.1", cve=c, affected=r) for c, r in (("CVE-A", "<7.15.2"), ("CVE-B", "<7.19.1"))]
        texts = self.texts([a, mk("sc", findings=g)])
        self.assertEqual(len(texts), 2)


def git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


class Target(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "out.json"

    def run_main(self, argv, cwd=None):
        old = os.getcwd()
        os.chdir(cwd or self.root)
        try:
            with mock.patch.object(audit, "audit_dir", side_effect=lambda project, source, path, label, *a, **k: [audit.Audit(project, source, "composer", label)]) as dirs, \
                 mock.patch.object(audit, "audit_remote", side_effect=lambda project, slug, *a, **k: [audit.Audit(project, f"github {slug}", "npm", ".")]) as remote, \
                 contextlib.redirect_stdout(io.StringIO()):
                audit.main(argv + ["--json", str(self.out)])
        finally:
            os.chdir(old)
        return json.loads(self.out.read_text())["audits"], dirs, remote

    def test_dot_audits_only_the_current_repo(self):
        app = git_repo(self.root / "app")
        (app / "composer.json").write_text("{}")
        git_repo(self.root / "other").joinpath("composer.json").write_text("{}")
        with mock.patch.object(audit, "registry_repos", side_effect=AssertionError("registry read")):
            audits, _, remote = self.run_main([".", "--root", str(self.root)], cwd=app)
        self.assertEqual([(a["project"], a["path"]) for a in audits], [("app", ".")])
        remote.assert_not_called()

    def test_subdir_path_keeps_repo_name_and_relative_label(self):
        app = git_repo(self.root / "app")
        (app / "web").mkdir()
        (app / "web" / "package.json").write_text('{"dependencies": {"a": "1"}}')
        (app / "composer.json").write_text("{}")
        audits, _, _ = self.run_main(["./web"], cwd=app)
        self.assertEqual([(a["project"], a["path"]) for a in audits], [("app", "web")])

    def test_name_picks_local_clone_only(self):
        for name in ("app", "other"):
            git_repo(self.root / name).joinpath("composer.json").write_text("{}")
        reg = self.root / "reg.csv"
        reg.write_text("project name,id,git repo\nApp,app,git@github.com:o/app.git\nOther,other,git@github.com:o/other.git\n")
        audits, _, remote = self.run_main(["app", "--root", str(self.root), "--registry", str(reg)])
        self.assertEqual([a["project"] for a in audits], ["app"])
        remote.assert_not_called()

    def test_name_without_clone_uses_registry(self):
        reg = self.root / "reg.csv"
        reg.write_text("project name,id,git repo\nB,b,git@github.com:o/b.git\nC,c,git@github.com:o/c.git\n")
        audits, _, remote = self.run_main(["b", "--root", str(self.root), "--registry", str(reg)])
        self.assertEqual([a["project"] for a in audits], ["b"])
        self.assertEqual(remote.call_count, 1)

    def test_missing_path_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            self.run_main(["./nope"])
        self.assertEqual(cm.exception.code, 2)

    def test_unknown_name_is_a_usage_error(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_main(["ghost", "--root", str(self.root), "--registry", str(self.root / "none.csv")])


class Detail(unittest.TestCase):
    def audits(self):
        fix = "vitest@5.1.2 (major)"
        npm = mk("enm", "npm", [
            audit.Finding("tinypool", "critical", "pollution", installed="1.1.1", fix=fix, advisory="GHSA-aaaa", link="https://github.com/advisories/GHSA-aaaa"),
            audit.Finding("vite", "critical", "dev rce", installed="5.4.21", fix=fix, advisory="GHSA-bbbb", link="https://github.com/advisories/GHSA-bbbb"),
            audit.Finding("vite", "medium", "minor thing", installed="5.4.21", fix=fix, advisory="GHSA-cccc", link="https://github.com/advisories/GHSA-cccc"),
        ])
        comp = mk("sc", findings=[vuln("guzzlehttp/guzzle", installed="7.8.1", cve="CVE-2026-1", affected="<7.19.1", link="https://x/CVE-2026-1")])
        return [npm, comp]

    def test_tree_groups_project_fix_package_vulns(self):
        text = audit.detail_tree(self.audits(), "high")
        lines = text.splitlines()
        self.assertEqual(lines[0], "DETAILS (critical and high)")
        self.assertIn("enm (npm, .)", lines)
        self.assertIn("└─ npm install vitest@5.1.2 (major)", lines)
        self.assertIn("   ├─ tinypool 1.1.1", lines)
        self.assertIn("   │  └─ CRITICAL GHSA-aaaa pollution  https://github.com/advisories/GHSA-aaaa", lines)
        self.assertIn("   └─ vite 5.4.21", lines)
        self.assertIn("sc (composer, .)", lines)
        self.assertIn("└─ composer update guzzlehttp/guzzle to 7.19.1", lines)
        self.assertNotIn("GHSA-cccc", text)

    def test_all_includes_medium(self):
        text = audit.detail_tree(self.audits(), "low")
        self.assertTrue(text.startswith("DETAILS (all severities)"))
        self.assertIn("MEDIUM GHSA-cccc minor thing", text)

    def test_flag_adds_section_and_keeps_flat_list(self):
        out = self.root_out(["--detail"])
        self.assertIn("CRITICAL AND HIGH", out)
        self.assertIn("DETAILS (critical and high)", out)

    def root_out(self, flags):
        with tempfile.TemporaryDirectory() as tmp:
            repo = git_repo(Path(tmp) / "enm")
            (repo / "composer.json").write_text("{}")
            buf = io.StringIO()
            with mock.patch.object(audit, "audit_dir", return_value=self.audits()[:1]), contextlib.redirect_stdout(buf):
                audit.main([str(repo), "--json", str(Path(tmp) / "o.json")] + flags)
            return buf.getvalue()

    def test_no_flag_no_section(self):
        self.assertNotIn("DETAILS", self.root_out([]))


class GroupedUpdates(unittest.TestCase):
    def test_vendor_with_three_packages_gets_one_command(self):
        f = [vuln(f"symfony/{n}", cve=f"CVE-{i}") for i, n in enumerate(("cache", "mime", "yaml"))] + [vuln("symfony/yaml", cve="CVE-9")]
        got = audit.grouped_updates([mk("ht", findings=f + [vuln("guzzlehttp/guzzle")])])
        self.assertEqual(got, [{"project": "ht", "command": 'composer update "symfony/*"', "packages": 3, "advisories": 4}])

    def test_two_packages_is_not_enough(self):
        f = [vuln("symfony/cache"), vuln("symfony/mime", cve="CVE-2")]
        self.assertEqual(audit.grouped_updates([mk("ht", findings=f)]), [])

    def test_report_section_separate_from_suggestions(self):
        f = [vuln(f"symfony/{n}", cve=f"CVE-{i}") for i, n in enumerate(("cache", "mime", "yaml"))]
        text = audit.report([mk("ht", findings=f)], 30)
        self.assertIn('VENDOR-WIDE\n- composer update "symfony/*" in ht covers 3 packages, 3 advisories', text)
        tips = text[text.index("SUGGESTIONS"):text.index("VENDOR-WIDE")]
        self.assertIn("composer update symfony/cache", tips)


class LevelAndAll(unittest.TestCase):
    def test_level_medium_includes_medium(self):
        text = Detail.audits(None)
        tree = audit.detail_tree(text, "medium")
        self.assertTrue(tree.startswith("DETAILS (medium and above)"))
        self.assertIn("MEDIUM GHSA-cccc", tree)

    def test_level_critical_only(self):
        tree = audit.detail_tree(Detail.audits(None), "critical")
        self.assertTrue(tree.startswith("DETAILS (critical only)"))
        self.assertNotIn("HIGH ", tree)

    def test_level_flag_without_detail_turns_it_on(self):
        out = Detail.root_out(Detail("test_no_flag_no_section"), ["--level", "medium"])
        self.assertIn("DETAILS (medium and above)", out)

    def test_detail_no_longer_takes_all(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            audit.main([".", "--detail", "all", "--json", "/dev/null"])

    def run_scope(self, argv):
        with tempfile.TemporaryDirectory() as tmp:
            git_repo(Path(tmp) / "app").joinpath("composer.json").write_text("{}")
            with mock.patch.object(audit, "audit_dir", side_effect=lambda project, source, path, label, *a, **k: [audit.Audit(project, source, "composer", label)]), \
                 contextlib.redirect_stdout(io.StringIO()):
                audit.main(argv + ["--root", tmp, "--local-only", "--json", str(Path(tmp) / "o.json")])
                return json.loads((Path(tmp) / "o.json").read_text())["audits"]

    def test_all_forms_scan_everything(self):
        for argv in (["--all"], ["-A"], ["all"]):
            self.assertEqual([a["project"] for a in self.run_scope(argv)], ["app"], argv)

    def test_bare_run_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            self.run_scope([])
        self.assertEqual(cm.exception.code, 2)

    def test_all_and_target_conflict(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_scope([".", "--all"])


class ParentDir(unittest.TestCase):
    def run_in(self, cwd, argv):
        old = os.getcwd()
        os.chdir(cwd)
        try:
            with mock.patch.object(audit, "audit_dir", side_effect=lambda project, source, path, label, *a, **k: [audit.Audit(project, source, "composer", label)]), \
                 mock.patch.object(audit, "registry_repos", side_effect=AssertionError("registry read")), \
                 contextlib.redirect_stdout(io.StringIO()):
                audit.main(argv + ["--json", str(Path(cwd) / "o.json")])
            return [(a["project"], a["path"]) for a in json.loads((Path(cwd) / "o.json").read_text())["audits"]]
        finally:
            os.chdir(old)

    def test_dot_in_non_repo_audits_each_repo_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            git_repo(Path(tmp) / "api").joinpath("composer.json").write_text("{}")
            git_repo(Path(tmp) / "group" / "web").joinpath("composer.json").write_text("{}")
            got = self.run_in(tmp, ["."])
        self.assertEqual(sorted(got), [("api", "."), ("web", ".")])

    def test_plain_dir_without_repos_is_audited_as_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "loose"
            d.mkdir()
            (d / "composer.json").write_text("{}")
            got = self.run_in(d, ["."])
        self.assertEqual(got, [("loose", ".")])


class HyphenRange(unittest.TestCase):
    def test_full_upper_is_inclusive(self):
        self.assertEqual(audit.fix_from_range("3.11.7 - 3.371.3", "3.308.0"), ">3.371.3")

    def test_partial_upper_bumps_last_part(self):
        self.assertEqual(audit.fix_from_range("1.0 - 2.0", "1.5.0"), "2.1")
        self.assertEqual(audit.fix_from_range("1.0 - 2", "1.5.0"), "3")

    def test_outside_range_ignored(self):
        self.assertEqual(audit.fix_from_range("3.11.7 - 3.371.3|>=4.0.0,<4.2.0", "4.1.0"), "4.2.0")
        self.assertEqual(audit.fix_from_range("3.11.7 - 3.371.3", "3.400.0"), "")

    def test_tip_says_past_for_inclusive_upper(self):
        f = vuln("aws/aws-sdk-php", installed="3.308.0", cve="", affected="3.11.7 - 3.371.3", advisory="PKSA-1")
        (tip, *_) = audit.suggestions([mk("sc", findings=[f])])
        self.assertEqual(tip["text"], "composer update aws/aws-sdk-php past 3.371.3 in sc (fixes PKSA-1, minor)")

    def test_detail_header_says_past(self):
        f = vuln("aws/aws-sdk-php", installed="3.308.0", affected="3.11.7 - 3.371.3")
        self.assertIn("└─ composer update aws/aws-sdk-php past 3.371.3", audit.detail_tree([mk("sc", findings=[f])]))

    def test_highest_target_mixes_forms(self):
        a = vuln("x/y", installed="1.0.0", cve="CVE-A", affected="<1.2.0")
        b = vuln("x/y", installed="1.0.0", cve="CVE-B", affected="1.0.0 - 1.3.0")
        (tip, *_) = audit.suggestions([mk("p", findings=[a, b])])
        self.assertTrue(tip["text"].startswith("composer update x/y past 1.3.0 in p"), tip["text"])
