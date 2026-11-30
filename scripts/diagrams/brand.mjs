// Brands the raw Mermaid PNG images: one white canvas at least MIN_WIDTH px wide with the diagram
// centred, plus a band below it that holds the small Contractum logo (the seal from
// ui/public/favicon.svg and the Saira 700 wordmark) in the bottom-right corner, so the logo never
// overlaps the diagram. It also writes a tEXt chunk with the SHA-256 of the inputs, which
// tests/repo/test_docs_diagrams.py recomputes to prove every PNG is rendered from its current
// source and the current shared style.
//
// Runs inside the pinned Mermaid CLI image (it reuses that image's Puppeteer and Chromium), started
// by scripts/render-diagrams.sh:
//   node brand.mjs <raw-png-dir> <out-dir> <name>...
// Paths are relative to the repository root, which is the working directory (/data).
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { readFileSync, realpathSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { crc32 } from "node:zlib";

// Puppeteer comes from the node_modules folder the image installed the Mermaid CLI into, found from
// the mmdc binary on PATH rather than a fixed path inside the image.
const mmdc = realpathSync(execFileSync("sh", ["-c", "command -v mmdc"], { encoding: "utf8" }).trim());
const modules = mmdc.slice(0, mmdc.lastIndexOf("/node_modules/") + "/node_modules/".length);
const require = createRequire(modules);
const puppeteer = require("puppeteer");

// Sizes in image pixels; the diagrams render at scale 2, so 2 px is 1 CSS px on the docs page.
const MIN_WIDTH = 1600; // 800 CSS px: a narrow diagram shows at its natural size on the page
const PAD = 32; // around the Mermaid output, which has its own 16 px margin
const LOGO = 44; // seal edge
const WORDMARK = 28; // wordmark font size
const GAP = 14; // seal to wordmark
const BAND_TOP = 24; // diagram bottom to logo top
const INSET_RIGHT = 40;
const INSET_BOTTOM = 32;
const BAND = BAND_TOP + LOGO + INSET_BOTTOM;
// Text and canvas colors: tokens heading #111827 and neutral-primary #FFFFFF.
const HEADING = "#111827";
const CANVAS = "#FFFFFF";

// Kept in step with tests/repo/test_docs_diagrams.py (source_digest).
const STYLE_INPUTS = [
  "docs/diagrams/style/classes.mmd",
  "docs/diagrams/style/mermaid.config.json",
  "docs/diagrams/style/mermaid.css",
  "ui/public/favicon.svg",
];
const CHUNK_KEYWORD = "contractum-diagram";

function sourceDigest(name) {
  const hash = createHash("sha256");
  for (const path of [`docs/diagrams/${name}.mmd`, ...STYLE_INPUTS]) {
    const text = readFileSync(path).toString("latin1").replaceAll("\r\n", "\n");
    hash.update(path, "utf8");
    hash.update("\0");
    hash.update(Buffer.from(text, "latin1"));
    hash.update("\0");
  }
  return hash.digest("hex");
}

function pngSize(buffer) {
  return { width: buffer.readUInt32BE(16), height: buffer.readUInt32BE(20) };
}

function withTextChunk(png, keyword, text) {
  const data = Buffer.concat([Buffer.from(keyword, "latin1"), Buffer.from([0]), Buffer.from(text, "latin1")]);
  const type = Buffer.from("tEXt", "latin1");
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([type, data])) >>> 0);
  const afterHeader = 8 + 4 + 4 + 13 + 4; // signature, then the IHDR chunk
  return Buffer.concat([png.subarray(0, afterHeader), length, type, data, crc, png.subarray(afterHeader)]);
}

const [rawDir, outDir, ...names] = process.argv.slice(2);
const seal = readFileSync("ui/public/favicon.svg", "utf8");
const browser = await puppeteer.launch({
  executablePath: "/usr/bin/chromium-browser",
  args: ["--no-sandbox", "--font-render-hinting=none"],
});
try {
  const page = await browser.newPage();
  for (const name of names) {
    const raw = readFileSync(`${rawDir}/${name}.png`);
    const { width, height } = pngSize(raw);
    const canvasWidth = Math.max(width + 2 * PAD, MIN_WIDTH);
    const canvasHeight = PAD + height + BAND;
    const left = Math.floor((canvasWidth - width) / 2);
    await page.setViewport({ width: canvasWidth, height: canvasHeight, deviceScaleFactor: 1 });
    await page.setContent(
      `<!doctype html><html><head><style>
        html, body { margin: 0; background: ${CANVAS}; }
        .canvas { position: relative; width: ${canvasWidth}px; height: ${canvasHeight}px; overflow: hidden; }
        .diagram { position: absolute; left: ${left}px; top: ${PAD}px; width: ${width}px; height: ${height}px; }
        .logo { position: absolute; right: ${INSET_RIGHT}px; bottom: ${INSET_BOTTOM}px; height: ${LOGO}px;
                display: flex; align-items: center; gap: ${GAP}px; }
        .logo svg { width: ${LOGO}px; height: ${LOGO}px; display: block; }
        .logo span { font-family: Saira; font-weight: 700; font-size: ${WORDMARK}px; line-height: 1;
                     letter-spacing: -0.01em; color: ${HEADING}; }
      </style></head><body><div class="canvas">
        <img class="diagram" alt="" src="data:image/png;base64,${raw.toString("base64")}">
        <div class="logo">${seal}<span>Contractum</span></div>
      </div></body></html>`,
      { waitUntil: "load" },
    );
    await page.evaluate(() => document.fonts.ready);
    const shot = Buffer.from(await page.screenshot({ type: "png" }));
    const branded = withTextChunk(shot, CHUNK_KEYWORD, `source-sha256=${sourceDigest(name)}`);
    writeFileSync(`${outDir}/${name}.png`, branded);
    console.log(`rendered ${outDir}/${name}.png`);
  }
} finally {
  await browser.close();
}
