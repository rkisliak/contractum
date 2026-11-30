#!/usr/bin/env bash
# Render the Mermaid sources in docs/diagrams/*.mmd to docs/images/diagrams/<name>.png, in one
# shared style with the Contractum logo in the bottom-right corner.
#
#   bash scripts/render-diagrams.sh            # every diagram
#   bash scripts/render-diagrams.sh index-1    # only the named diagrams
#
# The docs embed these PNG images instead of live Mermaid blocks, so a diagram looks the same in
# every browser and on GitHub (live rendering sized boxes before the page font loaded and clipped
# labels). The rules are in .claude/skills/keep-docs-current/rules/diagrams.md. Steps:
#   1. Convert the UI fonts (Inter for the text, Saira for the wordmark, from ui/node_modules at the
#      versions in ui/pnpm-lock.yaml) to TrueType with fontTools, so Chromium loads them as system
#      fonts and measures every label with the font it draws.
#   2. Append the shared node classes (docs/diagrams/style/classes.mmd) to every flowchart.
#   3. Render with the official Mermaid CLI image, pinned by digest, the shared config
#      (docs/diagrams/style/mermaid.config.json) and CSS (docs/diagrams/style/mermaid.css).
#   4. Brand each image with scripts/diagrams/brand.mjs in the same image: a white canvas, the logo
#      in a band below the diagram, and a tEXt chunk with the digest of the inputs.
# Run from anywhere; needs Docker, uv and the UI packages (pnpm --dir ui install --frozen-lockfile).
# Commit each source and its PNG together.
set -euo pipefail
IMAGE="minlag/mermaid-cli:12.0.1@sha256:18938e53497376d524e04b1fc0bf7b6d61a491ce9ff7032bb2855d57155acb10"
FONTTOOLS="fonttools==4.69.1"
BROTLI="brotli==1.2.1"
cd "$(dirname "$0")/.."

inter="ui/node_modules/@fontsource-variable/inter/files"
saira="ui/node_modules/@fontsource/saira/files"
fonts=(
  "$inter/inter-latin-wght-normal.woff2"
  "$inter/inter-latin-ext-wght-normal.woff2"
  "$saira/saira-latin-700-normal.woff2"
)
for font in "${fonts[@]}"; do
  if [[ ! -f "$font" ]]; then
    echo "missing $font: run 'pnpm --dir ui install --frozen-lockfile' first" >&2
    exit 2
  fi
done

if [[ $# -gt 0 ]]; then
  names=("$@")
else
  names=()
  for src in docs/diagrams/*.mmd; do names+=("$(basename "$src" .mmd)"); done
fi
for name in "${names[@]}"; do
  [[ -f "docs/diagrams/$name.mmd" ]] || { echo "no source docs/diagrams/$name.mmd" >&2; exit 2; }
done

# The work directory must be inside the repository: Docker Desktop shares it with the container.
mkdir -p .dev docs/images/diagrams
work="$(mktemp -d "$PWD/.dev/render-diagrams.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/fonts" "$work/src" "$work/raw"

uv run --quiet --no-project --with "$FONTTOOLS" --with "$BROTLI" python - "$work/fonts" "${fonts[@]}" <<'PY'
import sys
from pathlib import Path

from fontTools.ttLib import TTFont

out = Path(sys.argv[1])
for source in sys.argv[2:]:
    font = TTFont(source)
    font.flavor = None
    font.save(out / (Path(source).name.removesuffix(".woff2") + ".ttf"))
PY

for name in "${names[@]}"; do
  src="docs/diagrams/$name.mmd"
  if grep -v -E '^[[:space:]]*(%%.*)?$' "$src" | head -n 1 | grep -q -E '^[[:space:]]*(flowchart|graph)([[:space:]]|$)'; then
    { cat "$src"; printf '\n'; cat docs/diagrams/style/classes.mmd; } > "$work/src/$name.mmd"
  else
    cp "$src" "$work/src/$name.mmd"
  fi
done

rel="${work#"$PWD"/}"
run=(docker run --rm -u "$(id -u):$(id -g)" -e XDG_CACHE_HOME=/tmp -v "$PWD:/data"
  -v "$PWD/$rel/fonts:/usr/share/fonts/contractum:ro" --entrypoint sh "$IMAGE")
"${run[@]}" -c '
  set -e
  for name in "$@"; do
    mmdc -p /puppeteer-config.json -q -s 2 -b white \
      -c docs/diagrams/style/mermaid.config.json -C docs/diagrams/style/mermaid.css \
      -i "'"$rel"'/src/$name.mmd" -o "'"$rel"'/raw/$name.png"
  done
  node scripts/diagrams/brand.mjs "'"$rel"'/raw" docs/images/diagrams "$@"
' sh "${names[@]}"
