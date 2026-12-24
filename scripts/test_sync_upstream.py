#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml==6.0.2", "jsonschema==4.23.0"]
# ///
"""End-to-end check of sync_upstream.py against throwaway git repositories."""
import contextlib
import io
import subprocess
import tempfile
from pathlib import Path

import yaml

import sync_upstream as s


def sh(cwd, *args):
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *ident, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def pkgs(*names):
    return "## Blank lines between all entries\n" + "\n".join(f"Package: {n}\n" for n in names)


with tempfile.TemporaryDirectory() as tmp:
    up, origin, work = (Path(tmp) / d for d in ("up", "origin", "work"))
    sh(tmp, "init", "-q", "-b", "devel", str(up))
    sh(tmp, "init", "-q", "--bare", str(origin))
    sh(tmp, "init", "-q", str(work))
    sh(work, "remote", "add", "origin", str(origin))

    def upstream(**files):
        for name, text in files.items():
            (up / f"{name.replace('_', '-')}.txt").write_text(text)
        sh(up, "add", "-A")
        sh(up, "commit", "-qm", "x")

    def run(*extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = s.main(["--repo", str(work), "--upstream", str(up), *extra])
        return code, out.getvalue()

    def tip(branch):
        return sh(origin, "rev-parse", branch)

    def entry(branch, name):
        return yaml.safe_load(sh(origin, "show", f"{branch}:packages/{name}.yaml"))

    many = [f"pkg{i}" for i in range(s.MAX_REMOVALS + 1)]
    upstream(software=pkgs("limma", "yes", *many))
    sh(up, "branch", "RELEASE_3_9")
    upstream(data_experiment=pkgs("affydata"), software_testing=pkgs("limma", "gone"),
             exemptions=pkgs("affydata").rstrip() + "\nExemptions: no_large_files\n")

    # Without --push nothing is published.
    assert run()[0] == 0 and sh(origin, "branch") == ""

    # devel is the version after the newest release: 3.9 -> 3.10.
    code, out = run("--push")
    assert code == 0, out
    assert sh(origin, "branch", "--format=%(refname:short)").split() == ["RELEASE_3_10", "RELEASE_3_9"]
    assert entry("RELEASE_3_10", "affydata") == {
        "name": "affydata", "repository": "data-experiment", "exemptions": ["no_large_files"]}
    assert entry("RELEASE_3_10", "limma") == {"name": "limma", "repository": "software", "tags": ["testing"]}
    assert entry("RELEASE_3_9", "yes")["name"] == "yes"
    assert sh(origin, "show", "RELEASE_3_9:packages/limma.yaml") == "name: limma\nrepository: software"
    assert sh(origin, "show", "RELEASE_3_10:packages/limma.yaml") == (
        "name: limma\nrepository: software\ntags: [testing]")
    assert "software-testing.txt: gone" in out

    # Nothing new upstream, nothing committed.
    before = tip("RELEASE_3_10")
    assert run("--push")[0] == 0 and tip("RELEASE_3_10") == before

    # Bad input leaves the published branch alone, and the other branch still syncs.
    good = pkgs("limma", "yes", *many)
    for bad in (good + "\nPackge: typo\n", good + "\nPackage: limma\n", good + "\nPackage: Limma\n",
                good + "\nPackage: affydata\n", good + "\nPackage: bad_name\n", pkgs("limma", "yes"), ""):
        upstream(software=bad)
        code, out = run("--push")
        assert code == 1 and "RELEASE_3_10: FAILED" in out and "RELEASE_3_9 (" in out, out
        assert tip("RELEASE_3_10") == before
    upstream(software=good, exemptions="Package: affydata\nExemptions: made_up\n")
    assert run("--push")[0] == 1 and tip("RELEASE_3_10") == before

    # --allow-unusual accepts the large removal.
    upstream(software=pkgs("limma"), exemptions="")
    assert run("--push")[0] == 1
    assert run("--push", "--allow-unusual")[0] == 0 and tip("RELEASE_3_10") != before

    # Upstream branches 3.10: it takes over RELEASE_3_10 and devel moves to 3.11.
    sh(up, "branch", "RELEASE_3_10")
    upstream(software=pkgs("limma", "edgeR"))
    code, out = run("--push")
    assert code == 0, out
    assert "packages/edgeR.yaml" in sh(origin, "ls-tree", "-r", "--name-only", "RELEASE_3_11")
    assert "packages/edgeR.yaml" not in sh(origin, "ls-tree", "-r", "--name-only", "RELEASE_3_10")
    assert "branch: RELEASE_3_10" in sh(origin, "show", "RELEASE_3_10:upstream.yaml")

    # Rewritten upstream history is refused.
    before = tip("RELEASE_3_11")
    sh(up, "commit", "-q", "--amend", "-m", "rewritten")
    code, out = run("--push")
    assert code == 1 and "rewritten" in out and tip("RELEASE_3_11") == before

print("test_sync_upstream: OK")
