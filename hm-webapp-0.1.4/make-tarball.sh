#!/bin/bash
# make-tarball.sh -- build hm-webapp-<version>.tgz from the VERSION file.
#   ./make-tarball.sh [output-dir]      (default: parent directory)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[[ -f VERSION ]] || { echo "No VERSION file" >&2; exit 1; }
VERSION="$(tr -d '[:space:]' < VERSION)"
[[ "$VERSION" =~ ^[0-9A-Za-z._-]+$ ]] || { echo "Odd version string: $VERSION" >&2; exit 1; }
NAME="hm-webapp-$VERSION"
OUTDIR="${1:-..}"
mkdir -p "$OUTDIR"
tar --exclude='__pycache__' --exclude='*.pyc' --exclude='*.tgz' --exclude='.git' \
    --transform "s,^\.,$NAME," -czf "$OUTDIR/$NAME.tgz" .
echo "$OUTDIR/$NAME.tgz"
