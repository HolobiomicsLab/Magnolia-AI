# Releasing Magnolia

A release contains wheels for `compchem-tools`, `compchem-memory` and `magnolia-skills`,
the OpenCode Desktop plugin tarball, and `SHA256SUMS.txt`. The version's changelog section
becomes the release description.

1. In a pull request, add any pending entries under **Unreleased** in `CHANGELOG.md` and run
   `python3 opencode_cc_mem/scripts/release_version.py X.Y.Z` from the repository root.
   Review the version bump and changelog, then merge the pull request into `master`.
2. The maintainer tags the merged commit on `master` as `vX.Y.Z` and pushes that tag.
   The **Release** workflow builds the files and opens a draft GitHub release. It refuses
   a tag that is not on `master`.
3. Download the draft's assets into one directory and run `sha256sum --check SHA256SUMS.txt`
   (or `shasum -a 256 --check SHA256SUMS.txt` on macOS). Review the files and release notes,
   then publish the draft by hand.

Packages stay on GitHub. The workflow never publishes to npm or PyPI and never makes a
release public. The files do not replace a checkout yet: the launcher, the rules and the
skills are not packaged, so installation still starts from the repository. Leave published tags in place and fix a wrong release in the next patch version.

## Trial build

Locally, use Node 20 and a Python 3.12 virtual environment. From the repository root, run:

```bash
python -m pip install build
outdir=$(mktemp -d)
.github/scripts/release-build.sh "$outdir" --untagged
```

In GitHub, choose **Actions → Release → Run workflow** and select the branch to build.
The trial produces a `magnolia-release` workflow artifact with the files, including
`RELEASE_NOTES.md`.

The build packs the files git tracks: a new source file that is not yet added to git is
left out of a local trial.
