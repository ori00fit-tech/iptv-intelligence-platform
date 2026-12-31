"""Release tooling: the ZIP and the dependency check."""
import subprocess
import zipfile

import pytest

from tests.conftest import ROOT
from tools import audit, build_zip


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """A small repository that also holds private files that were never committed."""
    d = tmp_path / "repo"
    (d / "app").mkdir(parents=True)
    (d / "data").mkdir()
    (d / ".github").mkdir()
    (d / "app" / "__init__.py").write_bytes(b'__version__ = "9.9.9"\n')
    (d / "run.py").write_bytes(b"print('hi')\n")
    (d / ".github" / "x.yml").write_bytes(b"x\n")
    for k in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{k}_NAME", "t")
        monkeypatch.setenv(f"{k}_EMAIL", "t@example.com")
        monkeypatch.setenv(f"{k}_DATE", "2026-01-02T03:04:06Z")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=d, check=True)
    (d / "data" / "private.db").write_text("secret")
    (d / "run.py").write_text("uncommitted change")
    monkeypatch.setattr(build_zip, "ROOT", d)
    return d


def test_zip_holds_only_committed_files(repo, tmp_path):
    path = build_zip.build(tmp_path / "out")
    assert path.name == "iptv-intelligence-9.9.9.zip"
    with zipfile.ZipFile(path) as z:
        assert z.namelist() == ["iptv-intelligence/app/__init__.py", "iptv-intelligence/run.py"]
        assert z.read("iptv-intelligence/run.py") == b"print('hi')\n"
        assert z.infolist()[0].date_time == (2026, 1, 2, 3, 4, 6)


def test_zip_is_reproducible(repo, tmp_path, monkeypatch):
    first = build_zip.build(tmp_path / "a").read_bytes()
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=true", str(repo),
                    str(tmp_path / "clone")], check=True)
    monkeypatch.setattr(build_zip, "ROOT", tmp_path / "clone")
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert build_zip.build(tmp_path / "b").read_bytes() == first


def report(vuln_id, fixes):
    return {"dependencies": [{"name": "x", "version": "1", "vulns": [
        {"id": vuln_id, "aliases": [], "fix_versions": fixes}]}]}


def test_audit_accepts_only_listed_vulnerabilities_without_a_fix():
    known = next(iter(audit.ACCEPTED))
    assert audit.problems(report(known, [])) == []
    assert "fixed in 2" in audit.problems(report(known, ["2"]))[0]
    assert "no fix" in audit.problems(report("CVE-0000-1", []))[0]
    assert audit.problems({"dependencies": [{"name": "y", "skip_reason": "?"}]})


def test_project_files_that_must_stay_private_are_ignored():
    if not (ROOT / ".git").exists():
        return                                    # running from the release ZIP
    names = ["data/iptv_intelligence.db", "b.iptvbak", "secret.key", "k.pem", "app.log", "dist/x"]
    r = subprocess.run(["git", "check-ignore", *names], cwd=ROOT, capture_output=True, text=True)
    assert r.stdout.split() == names
