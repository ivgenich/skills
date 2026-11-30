#!/usr/bin/env bash
# install-deps.sh - install cv-tailor's one Node dependency (pdfjs-dist, for PDF text extraction)
# into a cache directory outside the skill, so a plugin update does not wipe it.
#
#   bash install-deps.sh            install into ${XDG_CACHE_HOME:-$HOME/.cache}/cv-tailor
#   bash install-deps.sh --check    only report whether render.mjs can find Chrome and pdfjs
#
# Needs Node >= 22.13 (pdfjs-dist 6.4.299 requires it) and npm. Installs with --omit=optional:
# the optional canvas package is only for drawing pages, never for text extraction. Rendering
# also needs Chrome or Chromium; render.mjs finds it ($CV_TAILOR_CHROME, the macOS app bundles,
# then google-chrome / google-chrome-stable / chromium / chromium-browser on PATH).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${XDG_CACHE_HOME:-$HOME/.cache}/cv-tailor"

if [ "${1:-}" = "--check" ]; then
  exec node "$HERE/render.mjs" --check
fi

command -v node >/dev/null 2>&1 || { echo "install-deps.sh: node not found; install Node >= 22.13" >&2; exit 2; }
command -v npm >/dev/null 2>&1 || { echo "install-deps.sh: npm not found" >&2; exit 2; }
node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>22||(a===22&&b>=13)?0:1)' || {
  echo "install-deps.sh: Node $(node --version) is too old; pdfjs-dist 6.4.299 needs Node >= 22.13" >&2
  exit 2
}

mkdir -p "$DEST"
cp "$HERE/package.json" "$HERE/package-lock.json" "$DEST/"
( cd "$DEST" && npm ci --omit=optional --no-audit --no-fund )

PDFJS="$DEST/node_modules/pdfjs-dist/legacy/build/pdf.mjs"
if [ ! -f "$PDFJS" ]; then
  echo "install-deps.sh: npm finished but $PDFJS is missing" >&2
  exit 1
fi
echo "installed pdfjs-dist into $DEST"
echo "render.mjs looks there on its own; to point at it explicitly:"
echo "  export PDFJS_PATH=$PDFJS"
node "$HERE/render.mjs" --check || true
