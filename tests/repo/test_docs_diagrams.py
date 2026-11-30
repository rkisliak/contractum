"""Docs diagrams are pre-rendered PNG images in one shared style, never live Mermaid blocks.

Live Mermaid sized each box before the page font loaded and clipped labels in some browsers, so
every diagram has a source in docs/diagrams/<name>.mmd and a committed PNG rendered by
scripts/render-diagrams.sh, and the pages embed the PNG image. The style rules are in
.claude/skills/keep-docs-current/rules/diagrams.md; this module checks the mechanical ones.
"""

from __future__ import annotations

import hashlib
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
SOURCES = DOCS / "diagrams"
STYLE = SOURCES / "style"
IMAGES = DOCS / "images" / "diagrams"
RENDER_SCRIPT = ROOT / "scripts" / "render-diagrams.sh"
BRAND_SCRIPT = ROOT / "scripts" / "diagrams" / "brand.mjs"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
IMAGE_LINK = re.compile(r"!\[[^\]]+\]\(([^)]*images/diagrams/[^)]+\.png)\)")
# The inputs whose digest scripts/diagrams/brand.mjs writes into each PNG, after the source.
STYLE_INPUTS = [
    "docs/diagrams/style/classes.mmd",
    "docs/diagrams/style/mermaid.config.json",
    "docs/diagrams/style/mermaid.css",
    "ui/public/favicon.svg",
]
CHUNK_KEYWORD = b"contractum-diagram"
MIN_WIDTH = 1600  # brand.mjs widens every canvas to 800 CSS px at scale 2
MAX_WIDTH = 2600
MAX_HEIGHT = 6000


def _pages() -> list[Path]:
    return sorted(p for p in DOCS.rglob("*.md") if "diagrams" not in p.parts)


def _sources() -> list[Path]:
    return sorted(SOURCES.glob("*.mmd"))


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    chunks, i = [], 8
    while i < len(data):
        (length,) = struct.unpack(">I", data[i : i + 4])
        chunks.append((data[i + 4 : i + 8], data[i + 8 : i + 8 + length]))
        i += 12 + length
    return chunks


def _source_digest(name: str) -> str:
    digest = hashlib.sha256()
    for rel in [f"docs/diagrams/{name}.mmd", *STYLE_INPUTS]:
        text = (ROOT / rel).read_bytes().replace(b"\r\n", b"\n")
        digest.update(rel.encode())
        digest.update(b"\0")
        digest.update(text)
        digest.update(b"\0")
    return digest.hexdigest()


def _semantic_classes() -> set[str]:
    text = (STYLE / "classes.mmd").read_text(encoding="utf-8")
    return set(re.findall(r"^classDef\s+(\w+)\s", text, re.MULTILINE))


def test_no_live_mermaid_blocks() -> None:
    hits = [
        str(p.relative_to(ROOT))
        for p in [*_pages(), ROOT / "README.md"]
        if "```mermaid" in p.read_text(encoding="utf-8")
    ]
    assert hits == []


def test_every_source_has_a_png_and_every_png_a_source() -> None:
    sources = {p.stem for p in _sources()}
    images = {p.stem for p in IMAGES.glob("*.png")}
    assert sources, "no diagram sources found"
    assert sources == images
    for png in IMAGES.glob("*.png"):
        assert png.read_bytes()[:8] == PNG_MAGIC, png.name


def test_every_diagram_is_embedded_once_and_links_resolve() -> None:
    used: list[str] = []
    for page in _pages():
        for target in IMAGE_LINK.findall(page.read_text(encoding="utf-8")):
            resolved = (page.parent / target).resolve()
            assert resolved.is_file(), f"{page.relative_to(ROOT)}: {target}"
            used.append(resolved.stem)
    assert sorted(used) == sorted(p.stem for p in IMAGES.glob("*.png"))


def test_sources_set_no_colors_or_theme_of_their_own() -> None:
    """All look-and-feel comes from docs/diagrams/style/, so every diagram matches."""
    banned = [
        (re.compile(r"%%\{"), "an init directive"),
        (re.compile(r"^\s*classDef\b", re.MULTILINE), "a classDef"),
        (re.compile(r"^\s*(style|linkStyle)\s", re.MULTILINE), "a style line"),
        (re.compile(r"#[0-9A-Fa-f]{3,8}\b"), "a hex color"),
        (re.compile(r"\bautonumber\b"), "autonumber (number steps by hand to match the text)"),
    ]
    hits = [
        f"{src.name}: {what}"
        for src in _sources()
        for pattern, what in banned
        if pattern.search(src.read_text(encoding="utf-8"))
    ]
    assert hits == []


def test_flowcharts_use_only_the_semantic_classes() -> None:
    allowed = _semantic_classes()
    assert allowed, "no classDef in docs/diagrams/style/classes.mmd"
    unknown = sorted(
        f"{src.name}: {name}"
        for src in _sources()
        for name in re.findall(r":::(\w+)", src.read_text(encoding="utf-8"))
        if name not in allowed
    )
    assert unknown == []


def test_shared_classes_use_only_design_token_colors() -> None:
    """Every class color is a light-theme value from the UI token sheet."""
    tokens = (ROOT / "ui" / "src" / "styles" / "tokens.css").read_text(encoding="utf-8")
    light = tokens.split("@media (prefers-color-scheme: dark)")[0]
    palette = {h.upper() for h in re.findall(r"#[0-9A-Fa-f]{6}\b", light)}
    used = set()
    for name in ("classes.mmd", "mermaid.config.json", "mermaid.css"):
        used |= {h.upper() for h in re.findall(r"#[0-9A-Fa-f]{6}\b", (STYLE / name).read_text())}
    assert used, "no colors found in the shared style"
    assert sorted(used - palette) == []


def test_render_script_applies_the_shared_style_and_logo() -> None:
    script = RENDER_SCRIPT.read_text(encoding="utf-8")
    assert "-c docs/diagrams/style/mermaid.config.json" in script
    assert "-C docs/diagrams/style/mermaid.css" in script
    assert "docs/diagrams/style/classes.mmd" in script
    assert "scripts/diagrams/brand.mjs" in script
    assert re.search(r'IMAGE="[^"]+@sha256:[0-9a-f]{64}"', script), "image not pinned by digest"
    brand = BRAND_SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r'"([^"]+)"', brand.split("STYLE_INPUTS = [")[1].split("]")[0]) == (
        STYLE_INPUTS
    )
    assert "ui/public/favicon.svg" in brand


def test_every_png_is_rendered_from_its_current_source_and_style() -> None:
    """brand.mjs stamps each PNG with the digest of its source and the shared style.

    A stale PNG (source or style edited, not re-rendered) or a PNG made by another tool (no
    stamp, so no logo band either) fails here. Fix: bash scripts/render-diagrams.sh.
    """
    problems = []
    for png in sorted(IMAGES.glob("*.png")):
        data = png.read_bytes()
        chunks = _png_chunks(data)
        width, height = struct.unpack(">II", chunks[0][1][:8])
        if not MIN_WIDTH <= width <= MAX_WIDTH or height > MAX_HEIGHT:
            problems.append(f"{png.name}: {width}x{height} px is outside the size limits")
        stamps = [
            body.split(b"\0", 1)[1].decode()
            for kind, body in chunks
            if kind == b"tEXt" and body.split(b"\0", 1)[0] == CHUNK_KEYWORD
        ]
        expected = f"source-sha256={_source_digest(png.stem)}"
        if stamps != [expected]:
            problems.append(f"{png.name}: not rendered from the current source and style")
    assert problems == []
