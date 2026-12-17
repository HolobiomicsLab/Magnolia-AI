# Project-term scanner

Blocks known project terms and peptide sequences from entering the public
repository.

The deny list is private. It is never stored in this repository. Set
`PROJECT_TERMS_DENY_FILE` to a local file, or set `PROJECT_TERMS_DENY` in CI.
Do not commit the list.

## Run

```bash
PROJECT_TERMS_DENY_FILE=/path/to/private/deny.txt \
  python3 opencode_cc_mem/scripts/check_project_terms.py --all
```

## Pre-commit hook

```bash
git config core.hooksPath .githooks
```

The hook uses `~/.config/magnolia/project-terms-deny.txt` by default.

## CI

Set the repository secret `PROJECT_TERMS_DENY` to the private list, one term
per line. The workflow writes it to a temporary file and runs the scanner.

## Release version

Run from the repository root with Python 3.11 or newer.

```bash
python3 opencode_cc_mem/scripts/release_version.py --check
python3 opencode_cc_mem/scripts/release_version.py X.Y.Z
```

The first command compares the package, `router_runner` and citation versions with `VERSION`,
and checks that `CHANGELOG.md` has one section for that version.
Replace `X.Y.Z` with the release number to update those files and date the
Unreleased entries. Use `--date YYYY-MM-DD` to override today's date.
