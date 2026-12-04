import { describe, expect, it, vi } from "vitest";
import { safeRedirect } from "./redirect";

describe("safeRedirect", () => {
  it.each([
    ["/", "/"],
    ["/folders/abc?tab=access#top", "/folders/abc?tab=access#top"],
    [undefined, "/"],
    ["", "/"],
    ["folders", "/"],
    ["//evil.example/x", "/"],
    ["/\\evil.example", "/"],
    ["https://evil.example", "/"],
    ["javascript:alert(1)", "/"],
    ["/\t/evil.example", "/"],
    ["/ok\nSet-Cookie: x=1", "/"],
    ["/?x=1", "/?x=1"],
    ["/signin?redirect=%2F", "/signin?redirect=%2F"],
    [" /leading-space", "/"],
  ])("maps %j to %j", (input, expected) => {
    expect(safeRedirect(input)).toBe(expected);
  });
});

describe("safeRedirect second check", () => {
  it("falls back when the URL parser resolves a path to another origin", () => {
    vi.stubGlobal(
      "URL",
      class {
        origin = "https://evil.example";
      },
    );
    expect(safeRedirect("/looks-local")).toBe("/");
    vi.unstubAllGlobals();
  });

  it("falls back when the URL parser refuses the path", () => {
    vi.stubGlobal(
      "URL",
      vi.fn(() => {
        throw new TypeError("Invalid URL");
      }),
    );
    expect(safeRedirect("/looks-local")).toBe("/");
    vi.unstubAllGlobals();
  });
});
