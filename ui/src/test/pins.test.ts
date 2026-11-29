import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// Offline supply-chain guard (T-8-SC): a loose range or a drifting toolchain
// version can never slip into ui/package.json unnoticed.
interface PackageJson {
  packageManager: string;
  engines: { node: string };
  dependencies: Record<string, string>;
  devDependencies: Record<string, string>;
}

const uiRoot = resolve(import.meta.dirname, "..", "..");
const pkg = JSON.parse(
  readFileSync(resolve(uiRoot, "package.json"), "utf8"),
) as PackageJson;
const nvmrc = readFileSync(resolve(uiRoot, ".nvmrc"), "utf8").trim();

const EXACT = /^\d+\.\d+\.\d+$/;

describe("pinned toolchain", () => {
  it.each([
    ["dependencies", pkg.dependencies],
    ["devDependencies", pkg.devDependencies],
  ])("every %s version is an exact x.y.z", (_group, deps) => {
    const entries = Object.entries(deps);
    expect(entries.length).toBeGreaterThan(0);
    const loose = entries.filter(([, version]) => !EXACT.test(version));
    expect(loose).toEqual([]);
  });

  it("pins pnpm through packageManager", () => {
    expect(pkg.packageManager).toBe("pnpm@12.23.0");
  });

  it("keeps engines.node equal to .nvmrc", () => {
    expect(nvmrc).toMatch(EXACT);
    expect(pkg.engines.node).toBe(nvmrc);
  });

  it("pins the editor packages at the versions recorded in ui/CLAUDE.md", () => {
    expect(pkg.dependencies["monaco-editor"]).toBe("0.57.0");
    expect(pkg.dependencies["@monaco-editor/react"]).toBe("4.7.0");
  });
});

// ui/CLAUDE.md "Pins" lists every dependency with its version; a bump that
// forgets the table (or a package added without a row) fails here.
const claudeMd = readFileSync(resolve(uiRoot, "CLAUDE.md"), "utf8");

function pinsTable(heading: string): Record<string, string> {
  const start = claudeMd.indexOf(heading);
  expect(start).toBeGreaterThanOrEqual(0);
  const rows: Record<string, string> = {};
  const lines = claudeMd.slice(start + heading.length).split("\n");
  let inTable = false;
  for (const line of lines) {
    if (!line.startsWith("|")) {
      if (inTable) break;
      continue;
    }
    inTable = true;
    const match = /^\|\s*`([^`]+)`\s*\|\s*(\S+)\s*\|$/.exec(line);
    if (match?.[1] !== undefined && match[2] !== undefined) {
      rows[match[1]] = match[2];
    }
  }
  return rows;
}

describe("ui/CLAUDE.md Pins tables", () => {
  it("lists exactly the runtime dependencies at their pinned versions", () => {
    expect(pinsTable("Runtime dependencies (`dependencies`):")).toEqual(
      pkg.dependencies,
    );
  });

  it("lists exactly the tooling dependencies at their pinned versions", () => {
    expect(pinsTable("Tooling (`devDependencies`):")).toEqual(
      pkg.devDependencies,
    );
  });

  it("names the pinned pnpm and the Playwright runner of @playwright/test", () => {
    const pnpm = pkg.packageManager.replace("pnpm@", "");
    expect(claudeMd).toContain(`| pnpm                 | ${pnpm} (`);
    expect(claudeMd).toContain(
      `mcr.microsoft.com/playwright:v${pkg.devDependencies["@playwright/test"] ?? ""}-noble`,
    );
  });
});
