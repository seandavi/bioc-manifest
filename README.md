# bioc-manifest

[![validate](https://github.com/seandavi/bioc-manifest/actions/workflows/validate.yml/badge.svg)](https://github.com/seandavi/bioc-manifest/actions/workflows/validate.yml)

The governance trust root for [bioc-build](https://github.com/seandavi/bioc-build):
one YAML file per package the build system is authorized to build, plus the
policy it builds under. Changes to `main` are **human pull requests only**. The
`RELEASE_x_y` branches are different: a daily job writes them, and bioc-build
doesn't read them (see [Mirror branches](#mirror-branches)). This list is "the manifest"; "the registry" is a different
repo, [bioc-registry](https://github.com/seandavi/bioc-registry), the trusted
data plane that serves built packages.

The build system pins a commit of this repo (`manifest_ref`) and refuses to
build a package that isn't listed here as `state: active` for the stream it's
building.

## Entry format

This is the format on `main`; the mirror branches use [another](#mirror-branches).

`packages/<name>.yaml`:

```yaml
name: msdata
git_url: https://git.bioconductor.org/packages/msdata
component: data-experiment        # data-experiment | workflows
profile: data-experiment          # key in policy.yaml
streams: [release, devel]         # which admin/manifest branches list it
state: active                     # active | deprecated
since: "2026-09-03"
```

`policy.yaml` holds the build settings per `profile` (check args, BioCheck
strictness) and a `policy_version` the build records against every attempt.

`versions.yaml` is the single source for the current Bioconductor release and
devel version pair; it drives which `RELEASE_<X_Y>` branch `scripts/import.py`
reads and which git branch and container tag (`bioconductor/bioconductor_docker:RELEASE_<X_Y>`
/ `:devel`) consumers of this repo build against. Nothing here or in
consuming repos fetches bioconductor.org for this — a release roll is a PR
bumping `versions.yaml`.

## Adding a package

Open a PR adding `packages/<name>.yaml` in the format above. It must pass
`.github/workflows/validate.yml`.

## Deprecating a package

Open a PR setting `state: deprecated` on its file and say why in the PR
description. The build system stops building it once the PR merges and the
build system's pinned commit moves.

## Regenerating from upstream

`packages/*.yaml` was seeded by `scripts/import.py`, which reads
`data-experiment.txt` and `workflows.txt` from Bioconductor's own
[admin/manifest](https://git.bioconductor.org/admin/manifest) on the `devel`
and current `RELEASE_<X_Y>` branches. It's idempotent and safe to rerun — it
refreshes `streams` but never touches `state` or `since` on an existing file.

```sh
python3 scripts/import.py
```

## Mirror branches

Each `RELEASE_x_y` branch holds the whole of upstream's
[admin/manifest](https://git.bioconductor.org/admin/manifest) for that
Bioconductor version, one file per package. Upstream's `devel` is the version
after its newest release branch: `RELEASE_3_25` while 3.24 is the release.
This is a trial of the format proposed in
[#3](https://github.com/seandavi/bioc-manifest/issues/3).

```yaml
# packages/affydata.yaml
name: affydata
repository: data-experiment       # software | data-annotation | data-experiment | workflows | books
exemptions: [no_large_files]      # optional, from exemptions.txt
```

Packages in `software-testing.txt` have `tags: [testing]`. The format is defined
by [manifest.schema.yaml](manifest.schema.yaml), copied to every branch, and
`upstream.yaml` on each branch records the upstream commit it came from.

[sync-upstream.yml](.github/workflows/sync-upstream.yml) runs daily. **Don't edit
these branches by hand**, because the next sync overwrites them. A branch isn't
updated, and the run fails, if a line can't be parsed, an entry breaks the
schema, the YAML doesn't match the `.txt` files, upstream rewrote its history,
or more than 100 packages would disappear. For the last two, run the workflow
by hand with `allow_unusual` once you've checked the change is real.

Exemptions and testing entries for packages in no repository are dropped and
listed in the run summary.

```sh
uv run --script scripts/sync_upstream.py       # build and check every branch; pushes nothing
uv run --script scripts/test_sync_upstream.py  # end-to-end test on throwaway repositories
```

## Validating

```sh
python3 scripts/validate.py            # checks packages/*.yaml + policy.yaml
python3 scripts/validate.py --selftest # proves the validator rejects a broken fixture
```

Both check `main` only, and are stdlib-only, no dependencies.
