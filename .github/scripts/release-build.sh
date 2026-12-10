#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 || ( $# -eq 2 && $2 != --untagged ) ]]; then
    echo "Usage: $0 <outdir> [--untagged]" >&2
    exit 2
fi

outdir=$1
if [[ $outdir != /* ]]; then
    outdir="$PWD/$outdir"
fi
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
cd "$repo"
version_script=opencode_cc_mem/scripts/release_version.py
python3 "$version_script" --check
version=$(cat VERSION)
tag="v$version"
if [[ $# -eq 1 ]]; then
    if [[ ${GITHUB_ACTIONS:-} == true ]]; then
        if [[ ${GITHUB_REF_TYPE:-} != tag || ${GITHUB_REF_NAME:-} != "$tag" ]]; then
            echo "Expected a build of tag $tag" >&2
            exit 1
        fi
    elif ! git tag --points-at HEAD | grep -Fx "$tag" >/dev/null; then
        echo "HEAD must carry tag $tag (use --untagged for a trial)" >&2
        exit 1
    fi
    if ! git diff --quiet HEAD --; then
        echo "Build tagged releases from a clean checkout" >&2
        exit 1
    fi
    # A release tag belongs on master: refuse a tag put on any other commit.
    if ! git merge-base --is-ancestor HEAD refs/remotes/origin/master 2>/dev/null; then
        echo "Tag $tag is not on origin/master (fetch it first, or tag a master commit)" >&2
        exit 1
    fi
fi

mkdir -p -- "$outdir"
outdir=$(cd -- "$outdir" && pwd -P)
if [[ -n $(ls -A "$outdir") ]]; then
    echo "Output directory must be empty: $outdir" >&2
    exit 1
fi

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mcp=opencode_cc_mem/mcp-servers
plugin=opencode_cc_mem/desktop_plugin

# Exclude local files and keep build products outside the checkout.
git ls-files -z -- LICENSE "$mcp" "$plugin" \
    | tar --null -T - -cf - \
    | tar -xf - -C "$scratch"

python3 "$version_script" --notes "$version" > "$outdir/RELEASE_NOTES.md"
for package in compchem-tools compchem-memory magnolia-skills; do
    python3 -m build --wheel --outdir "$outdir" "$scratch/$mcp/$package"
done

(
    cd "$scratch/$plugin"
    cp "$scratch/LICENSE" .
    ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci
    npm run build
    npm pack --pack-destination "$outdir"
)

cd "$outdir"
wheels=( *.whl )
tarball="magnolia-desktop-plugin-$version.tgz"
tar -tzf "$tarball" > "$scratch/tarball.txt"
cat "$scratch/tarball.txt"
for entry in package.json dist/index.js dist/index.d.ts dist/gui-experimental.cjs LICENSE README.md; do
    if ! grep -Fxq "package/$entry" "$scratch/tarball.txt"; then
        echo "Missing from $tarball: $entry" >&2
        exit 1
    fi
done
if ! grep -Eq '^package/assets/[^/]+\.LICENSE\.txt$' "$scratch/tarball.txt"; then
    echo "Missing third-party licence from $tarball" >&2
    exit 1
fi

python3 -m venv "$scratch/smoke"
smoke_python="$scratch/smoke/bin/python"
mkdir "$scratch/project"
(
    cd "$scratch/project"
    "$smoke_python" -m pip install "$outdir/"*.whl
    "$smoke_python" -m pip check
    MAGNOLIA_PROJECT_DIR="$scratch/project" \
        MAGNOLIA_RULES_DIR="$repo/opencode_cc_mem/rules" \
        MAGNOLIA_DISABLE_BACKGROUND_POLLER=1 \
        "$smoke_python" -c "import compchem_tools.server, compchem_memory.server"
)
echo "compchem_tools.server and compchem_memory.server imported cleanly"

if command -v sha256sum >/dev/null; then
    sha256sum "${wheels[@]}" "$tarball" > SHA256SUMS.txt
else
    shasum -a 256 "${wheels[@]}" "$tarball" > SHA256SUMS.txt
fi
printf 'Release files in %s\n' "$outdir"
printf '  %s\n' "${wheels[@]}" "$tarball" RELEASE_NOTES.md SHA256SUMS.txt
