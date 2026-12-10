#!/usr/bin/env python3
"""Check or update release metadata, or print a version's release notes."""

import argparse
from datetime import date
from pathlib import Path
import re
import shutil
import sys
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[2]
CITATION = "CITATION.cff"
CHANGELOG = "CHANGELOG.md"
VERSION_NUMBER = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
TOML_VERSION = r'^version[ \t]*=[ \t]*"(?P<value>[^"\r\n]*)"[ \t]*(?:#.*)?\r?$'
PY_VERSION = r'^__version__[ \t]*=[ \t]*"(?P<value>[^"\r\n]*)"[ \t]*(?:#.*)?\r?$'
JSON_VERSION = r'"version"[ \t]*:[ \t]*"(?P<value>[^"\r\n]*)"[ \t]*,?[ \t]*\r?$'
LOCK_PACKAGE_VERSION = (
    r'^  "packages"[ \t]*:[ \t]*\{[ \t]*\r?\n'
    r'(?:(?!^  \}).*\n)*?'
    r'^    ""[ \t]*:[ \t]*\{[ \t]*\r?\n'
    r'(?:(?!^    \}).*\n)*?^      ' + JSON_VERSION
)
FIRST_CITATION = (
    r'^# The repository carries no tag yet\. On the first release, add:(\r?\n)'
    r'#   version: "X\.Y\.Z"\r?\n#   date-released: "YYYY-MM-DD"(?:\r?\n)?\Z'
)
MANIFESTS = {
    f"opencode_cc_mem/mcp-servers/{name}/pyproject.toml": [("version", TOML_VERSION)]
    for name in ("compchem-tools", "compchem-memory", "magnolia-skills")
}
MANIFESTS.update({
    "opencode_cc_mem/router_runner/__init__.py": [("__version__", PY_VERSION)],
    "opencode_cc_mem/desktop_plugin/package.json": [("version", r"^  " + JSON_VERSION)],
    "opencode_cc_mem/desktop_plugin/package-lock.json": [
        ("version", r"^  " + JSON_VERSION),
        ('packages[""].version', LOCK_PACKAGE_VERSION),
    ],
    CITATION: [
        (field, rf'^{field}:[ \t]*(?P<quote>["\']?)(?P<value>[^"\'\r\n#]*?)(?P=quote)[ \t]*(?:#.*)?\r?$')
        for field in ("version", "date-released")
    ],
})


def valid_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def manifest_updates(root: Path, version: str, release_date: str | None) -> tuple[dict[Path, str], list[str]]:
    updates = {}
    errors = []
    for relative, fields in MANIFESTS.items():
        path = root / relative
        try:
            content = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeError) as error:
            errors.append(f"{relative}: {error}")
            continue

        if relative == CITATION and release_date is not None:
            content = re.sub(
                FIRST_CITATION,
                lambda match: f'version: "{version}"{match[1]}date-released: "{release_date}"{match[1]}',
                content,
                flags=re.MULTILINE,
            )

        for field, pattern in fields:
            matches = list(re.finditer(pattern, content, re.MULTILINE))
            if len(matches) != 1:
                errors.append(f"{relative} ({field}): expected one field, found {len(matches)}")
                continue
            match = matches[0]
            current = match["value"]
            if release_date is not None:
                value = release_date if field == "date-released" else version
                start, end = match.span("value")
                content = content[:start] + value + content[end:]
            elif field == "date-released":
                if not valid_date(current):
                    errors.append(f"{relative} ({field}): expected YYYY-MM-DD, found {current!r}")
            elif current != version:
                errors.append(f"{relative} ({field}): expected {version}, found {current!r}")
        updates[path] = content
    return updates, errors


def version_headings(content: str, version: str) -> list[re.Match]:
    return list(re.finditer(rf"^## {re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}[ \t]*\r?$", content, re.MULTILINE))


def release_changelog(content: str, version: str, release_date: str) -> str:
    headings = list(re.finditer(r"^## Unreleased[ \t]*(\r?\n|\Z)", content, re.MULTILINE))
    if len(headings) != 1:
        raise ValueError(f"{CHANGELOG}: expected one ## Unreleased heading")
    heading = headings[0]
    next_heading = re.search(r"^##[ \t]+", content[heading.end():], re.MULTILINE)
    end = heading.end() + next_heading.start() if next_heading else len(content)
    if not re.search(r"^[-+*][ \t]+\S", content[heading.end():end], re.MULTILINE):
        raise ValueError(f"{CHANGELOG}: Unreleased needs at least one entry")

    newline = heading[1]
    replacement = f"## Unreleased{newline}{newline}## {version} - {release_date}{newline}"
    return content[:heading.start()] + replacement + content[heading.end():]


def release_notes(content: str, version: str) -> str:
    """Return one version's changelog section as Markdown."""
    heading = re.search(rf"^## {re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}[ \t]*$", content, re.MULTILINE)
    if heading is None:
        raise ValueError(f"{CHANGELOG}: missing section for {version}")
    remainder = content[heading.end():]
    next_heading = re.search(r"^##[ \t]+", remainder, re.MULTILINE)
    body = remainder[:next_heading.start()] if next_heading else remainder
    return (heading[0] + body).rstrip() + "\n"


def replace_file(path: Path, content: str) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        draft = Path(temporary.name)
        try:
            temporary.write(content.encode("utf-8"))
            temporary.close()
            if path.exists():
                shutil.copymode(path, draft)
            else:
                draft.chmod(0o644)
            draft.replace(path)
        finally:
            draft.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="compare manifests to VERSION")
    mode.add_argument("--notes", metavar="X.Y.Z", help="print the changelog section for a version")
    mode.add_argument("version", metavar="X.Y.Z", nargs="?", help="prepare a release")
    parser.add_argument("--date", metavar="YYYY-MM-DD", help="release date (default: today)")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    args = parser.parse_args()
    root = args.root.resolve()

    try:
        if args.notes is not None:
            if not re.fullmatch(VERSION_NUMBER, args.notes):
                parser.error("--notes requires an X.Y.Z version")
            print(release_notes((root / CHANGELOG).read_text(encoding="utf-8"), args.notes), end="")
            return 0
        if args.check:
            version = (root / "VERSION").read_text(encoding="utf-8").strip()
            if not re.fullmatch(VERSION_NUMBER, version):
                raise ValueError("VERSION must contain one X.Y.Z version")
            release_date = None
        else:
            version = args.version
            if not re.fullmatch(VERSION_NUMBER, version):
                parser.error("version must be X.Y.Z")
            release_date = args.date if args.date is not None else date.today().isoformat()
            if not valid_date(release_date):
                parser.error("--date must be a valid YYYY-MM-DD date")
            changelog = release_changelog((root / CHANGELOG).read_bytes().decode("utf-8"), version, release_date)

        updates, errors = manifest_updates(root, version, release_date)
        if args.check:
            sections = version_headings((root / CHANGELOG).read_text(encoding="utf-8"), version)
            if len(sections) != 1:
                errors.append(f"{CHANGELOG}: expected one '## {version} - YYYY-MM-DD' section, found {len(sections)}")
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        if release_date is not None:
            # Keep the Unreleased entries available until all version fields are written.
            updates[root / "VERSION"] = version + "\n"
            updates[root / CHANGELOG] = changelog
            for path, content in updates.items():
                replace_file(path, content)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
