#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml==6.0.2", "jsonschema==4.23.0"]
# ///
"""Mirror Bioconductor's admin/manifest as one YAML file per package.

Every upstream RELEASE_x_y branch becomes a branch of the same name here.
Upstream `devel` becomes the version after the newest upstream release: with
RELEASE_3_24 the newest, devel is RELEASE_3_25.

Each branch is rebuilt from upstream, committed under refs/mirror/out/, read
back from that commit and compared with the .txt files. Only then, and only
with --push, does it go to origin. A branch that fails a check is left as it
was, the others carry on, and the exit status is 1.
"""
import argparse
import io
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM = "https://git.bioconductor.org/admin/manifest"
REPOSITORIES = ("software", "data-annotation", "data-experiment", "workflows", "books")
OTHER_FILES = ("exemptions.txt", "software-testing.txt")
# The most packages upstream removed from a branch in one day, 2018-2026, was 78.
MAX_REMOVALS = 100
BOT = "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"


class Problem(Exception):
    """This branch must not be published."""


def git(repo, *args, stdin=None):
    p = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True)
    if p.returncode:
        raise Problem(f"git {args[0]} failed: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def read_tree(repo, ref):
    """{path: text} for every file in a commit."""
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", "--format=tar", ref))) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar if m.isfile()}


def parse_txt(filename, text):
    """[(package, [exemption, ...])]. Any line that isn't understood is an error."""
    entries = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if key == "Package" and value:
            entries.append((value, []))
        elif key == "Exemptions" and value and filename == "exemptions.txt" and entries:
            entries[-1][1].extend(re.split(r"[,\s]+", value))
        else:
            raise Problem(f"{filename}:{number}: can't parse {line!r}")
    names = [name for name, _ in entries]
    repeated = sorted({n for n in names if names.count(n) > 1}) if len(set(names)) < len(names) else []
    if repeated:
        raise Problem(f"{filename}: listed twice: {', '.join(repeated)}")
    return entries


def convert(files):
    """Upstream .txt files -> ({package: entry}, [dropped orphan, ...])."""
    known = {f"{r}.txt" for r in REPOSITORIES} | set(OTHER_FILES)
    if unknown := sorted(f for f in files if f.endswith(".txt") and f not in known):
        raise Problem(f"unknown upstream file: {', '.join(unknown)}")
    packages, orphans = {}, []
    for repository in REPOSITORIES:
        for name, _ in parse_txt(f"{repository}.txt", files.get(f"{repository}.txt", "")):
            if name in packages:
                raise Problem(f"{name} is in both {packages[name]['repository']} and {repository}")
            packages[name] = {"name": name, "repository": repository}
    if not packages:
        raise Problem("upstream lists no packages")
    for name, exemptions in parse_txt("exemptions.txt", files.get("exemptions.txt", "")):
        if not exemptions:
            raise Problem(f"exemptions.txt: {name} has no Exemptions line")
        if name in packages:
            packages[name]["exemptions"] = exemptions
        else:
            orphans.append(f"exemptions.txt: {name}")
    for name, _ in parse_txt("software-testing.txt", files.get("software-testing.txt", "")):
        if name in packages:
            packages[name]["tags"] = ["testing"]
        else:
            orphans.append(f"software-testing.txt: {name}")
    return packages, orphans


def to_yaml(entry):
    """One `key: value` or `key: [a, b]` per line, so grep and line diffs work."""
    return "".join(
        f"{key}: [{', '.join(value)}]\n" if isinstance(value, list) else yaml.safe_dump({key: value})
        for key, value in entry.items()
    )


def load_packages(tree, validator):
    """Read packages/*.yaml back, checking the schema and what it can't express."""
    packages, folded = {}, {}
    for path, text in tree.items():
        if not path.startswith("packages/"):
            continue
        entry = yaml.load(text, getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        if error := next(validator.iter_errors(entry), None):
            raise Problem(f"{path}: {error.message}")
        name = entry["name"]
        if path != f"packages/{name}.yaml":
            raise Problem(f"{path}: name {name!r} doesn't match the filename")
        if other := folded.get(name.lower()):
            raise Problem(f"{name} and {other} differ only by case")
        folded[name.lower()] = name
        packages[name] = entry
    return packages


def check_round_trip(files, packages, orphans):
    """The YAML must hold exactly the .txt files' entries, less the reported orphans."""
    def lines(filename):
        return {" ".join(l.split()) for l in files.get(filename, "").splitlines() if l.startswith("Package:")}

    def package_lines(names):
        return {f"Package: {n}" for n in names}

    rebuilt = {f"{r}.txt": {n for n, e in packages.items() if e["repository"] == r} for r in REPOSITORIES}
    rebuilt["exemptions.txt"] = {n for n, e in packages.items() if "exemptions" in e}
    rebuilt["software-testing.txt"] = {n for n, e in packages.items() if "testing" in e.get("tags", [])}
    for filename, names in rebuilt.items():
        dropped = {o.split(": ")[1] for o in orphans if o.startswith(f"{filename}: ")}
        if package_lines(names | dropped) != lines(filename):
            raise Problem(f"{filename} doesn't survive the round trip")
    for name, exemptions in parse_txt("exemptions.txt", files.get("exemptions.txt", "")):
        if name in packages and packages[name]["exemptions"] != exemptions:
            raise Problem(f"exemptions for {name} don't survive the round trip")


def commit(repo, ref, parent, files, message):
    out = io.BytesIO()

    def data(text):
        raw = text.encode()
        out.write(b"data %d\n%s\n" % (len(raw), raw))

    out.write(f"commit {ref}\ncommitter {BOT} {int(time.time())} +0000\n".encode())
    data(message)
    if parent:
        out.write(f"from {parent}\n".encode())
    out.write(b"deleteall\n")
    for path, text in sorted(files.items()):
        out.write(f"M 100644 inline {path}\n".encode())
        data(text)
    out.write(b"done\n")
    git(repo, "fast-import", "--quiet", "--force", "--done", stdin=out.getvalue())


def refs(repo, prefix):
    out = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix).decode()
    return {r.removeprefix(prefix): sha for r, sha in (line.split() for line in out.splitlines())}


def version(branch):
    m = re.fullmatch(r"RELEASE_(\d+)_(\d+)", branch)
    return (int(m[1]), int(m[2])) if m else None


def plan(upstream):
    """[(branch here, upstream branch)], oldest first."""
    releases = sorted((b for b in upstream if version(b)), key=version)
    if not releases or "devel" not in upstream:
        raise Problem("upstream has no devel or no RELEASE_x_y branch")
    # ponytail: assumes the next version is x.(y+1); name it by hand if Bioconductor goes to 4.0
    major, minor = version(releases[-1])
    return [(b, b) for b in releases] + [(f"RELEASE_{major}_{minor + 1}", "devel")]


def check_change(repo, current, new_commit, packages):
    """Compare with what is published now."""
    tree = read_tree(repo, current)
    if "upstream.yaml" not in tree:
        raise Problem("the existing branch has no upstream.yaml, so this job didn't make it")
    old_commit = yaml.safe_load(tree["upstream.yaml"])["commit"]
    if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", old_commit, new_commit],
                      capture_output=True).returncode:
        raise Problem(f"upstream history was rewritten: {old_commit} isn't an ancestor of {new_commit}")
    old = {Path(p).stem for p in tree if p.startswith("packages/")}
    if len(gone := old - packages.keys()) > MAX_REMOVALS:
        raise Problem(f"{len(gone)} packages would be removed (limit {MAX_REMOVALS})")


def sync_branch(repo, url, branch, source, upstream_commit, current, parent, schema, allow_unusual):
    """Build and check one branch. Returns (new commit or None if unchanged, packages, orphans)."""
    files = read_tree(repo, upstream_commit)
    packages, orphans = convert(files)
    if current and not allow_unusual:
        check_change(repo, current, upstream_commit, packages)
    tree = {f"packages/{n}.yaml": to_yaml(e) for n, e in packages.items()}
    tree["manifest.schema.yaml"] = schema
    tree["upstream.yaml"] = (
        "# Generated by scripts/sync_upstream.py on main. Don't edit this branch: the next sync overwrites it.\n"
        + yaml.safe_dump({"url": url, "branch": source, "commit": upstream_commit}, sort_keys=False)
    )
    ref = f"refs/mirror/out/{branch}"
    commit(repo, ref, parent, tree, f"Sync {branch} from upstream {source}\n\nUpstream-Commit: {upstream_commit}\n")
    validator = jsonschema.Draft202012Validator(yaml.safe_load(schema))
    check_round_trip(files, load_packages(read_tree(repo, ref), validator), orphans)
    new = git(repo, "rev-parse", ref).decode().strip()
    if current and git(repo, "rev-parse", f"{new}^{{tree}}") == git(repo, "rev-parse", f"{current}^{{tree}}"):
        return None, packages, orphans
    return new, packages, orphans


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--push", action="store_true", help="push the branches that changed to origin")
    ap.add_argument("--allow-unusual", action="store_true",
                    help="accept rewritten upstream history or more removals than the limit")
    ap.add_argument("--upstream", default=UPSTREAM)
    ap.add_argument("--repo", type=Path, default=ROOT, help="git repository to work in")
    args = ap.parse_args(argv)
    repo, schema = args.repo, (ROOT / "manifest.schema.yaml").read_text()

    for ref in refs(repo, "refs/mirror/out/"):
        git(repo, "update-ref", "-d", f"refs/mirror/out/{ref}")
    git(repo, "fetch", "--quiet", "--no-tags", "--prune", args.upstream, "+refs/heads/*:refs/mirror/upstream/*")
    git(repo, "fetch", "--quiet", "--no-tags", "--prune", "origin", "+refs/heads/RELEASE_*:refs/mirror/current/RELEASE_*")
    upstream, published = refs(repo, "refs/mirror/upstream/"), refs(repo, "refs/mirror/current/")

    failed, previous = [], None
    for branch, source in plan(upstream):
        current = published.get(branch)
        try:
            # A new branch starts from the version before it, so git log and diff work across releases.
            new, packages, orphans = sync_branch(repo, args.upstream, branch, source, upstream[source],
                                                 current, current or previous, schema, args.allow_unusual)
            if new and args.push:
                git(repo, "push", "--quiet", "origin", f"{new}:refs/heads/{branch}")
        except Problem as e:
            failed.append(branch)
            previous = current or previous
            print(f"{branch}: FAILED: {e}")
            continue
        previous = new or current
        state = ("pushed" if args.push else "changed") if new else "unchanged"
        print(f"{branch} ({source} {upstream[source][:7]}): {len(packages)} packages, {state}")
        if orphans:
            print(f"  dropped, not in any repository: {'; '.join(orphans)}")
    if failed:
        print(f"{len(failed)} failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Problem as e:
        sys.exit(f"sync failed: {e}")
