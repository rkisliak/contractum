import { describe, expect, it } from "vitest";
import { roleLabel, childKindOf } from "@/features/access/roles";
import {
  PERMISSION_IDS,
  PERMISSION_TARGETS,
} from "@/features/access/permissionRegistry";
import { heldAccess } from "@/features/access/useHeldAccess";
import { makeMe } from "@/test/renderApp";
import {
  countedName,
  countLabel,
  isCurrent,
  NAV_SECTIONS,
  visibleSections,
} from "./nav";

function entryIds(sections: ReturnType<typeof visibleSections>): string[] {
  return sections.flatMap((section) =>
    section.entries.map((entry) => entry.id),
  );
}

describe("navigation registry", () => {
  it("shows every area to a global admin", () => {
    const ids = entryIds(
      visibleSections(
        heldAccess(makeMe({ global_permissions: [...PERMISSION_IDS] })),
      ),
    );
    expect(ids).toEqual([
      "home",
      "folders",
      "contracts",
      "templates",
      "glossary-terms",
      "glossary-review",
      "glossary-candidates",
      "rule-sets",
      "dry-run",
      "drift",
      "cards",
      "audit",
      "users",
      "groups",
      "service-accounts",
      "pats",
      "settings",
    ]);
  });

  // The Team editor on the live demo: baseline principal permissions globally (every signed-in
  // principal holds them) plus its capabilities on the Ledger team.
  const baseline = PERMISSION_IDS.filter(
    (permission) => PERMISSION_TARGETS[permission] === "principal",
  );
  const editor = makeMe({
    global_permissions: [...baseline],
    assignments: [
      {
        grant_id: "g",
        folder_id: "ledger",
        folder_path: "acme/payments/ledger",
        role: "team_editor",
        via_group_id: "group",
      },
    ],
  });
  const editorCaps = [
    "contract:create",
    "contract:delete",
    "contract:publish",
    "contract:read",
    "contract:read-metadata",
    "contract:read-published",
    "contract:update",
    "contract:validate",
    "contract:view",
    "folder:read",
    "glossary:read-approved",
    "ruleset:read-published",
  ];

  it("never shows an area for the baseline permissions every principal holds", () => {
    const ids = entryIds(visibleSections(heldAccess(editor, [editorCaps])));
    expect(ids).toEqual([
      "home",
      "folders",
      "contracts",
      "glossary-terms",
      "rule-sets",
      "cards",
    ]);
    expect(
      visibleSections(heldAccess(editor, [editorCaps])).map((s) => s.id),
    ).not.toContain("admin");
    // Without any folder capability only Home, Folders and Subscriptions remain.
    expect(entryIds(visibleSections(heldAccess(editor)))).toEqual([
      "home",
      "folders",
      "cards",
    ]);
  });

  it("shows an organization admin the admin screens its capabilities allow", () => {
    const ids = entryIds(
      visibleSections(
        heldAccess(editor, [
          [
            "group:read",
            "service-account:read",
            "audit:query",
            "template:read",
          ],
        ]),
      ),
    );
    expect(ids).toEqual(
      expect.arrayContaining([
        "templates",
        "audit",
        "groups",
        "service-accounts",
      ]),
    );
    expect(ids).not.toContain("users");
  });

  it("shows an Entra administrator Groups and Service accounts, where Entra registrations now live", () => {
    // entra:manage held at an Organization: no group, service-account or user permission at all.
    const ids = entryIds(
      visibleSections(heldAccess(editor, [["entra:manage"]])),
    );
    expect(ids).toEqual(expect.arrayContaining(["groups", "service-accounts"]));
    expect(ids).not.toContain("users");
    expect(ids).not.toContain("pats");
  });

  it("lists the Admin section as Users, Groups, Service accounts, Access tokens, Settings", () => {
    const admin = visibleSections(
      heldAccess(makeMe({ global_permissions: [...PERMISSION_IDS] })),
    ).find((section) => section.id === "admin");
    expect(admin?.entries.map((entry) => entry.label)).toEqual([
      "Users",
      "Groups",
      "Service accounts",
      "Access tokens",
      "Settings",
    ]);
  });

  it("shows Settings only to a holder of settings:read", () => {
    const reader = makeMe({
      global_permissions: PERMISSION_IDS.filter((id) => id !== "settings:read"),
    });
    const withIt = entryIds(
      visibleSections(
        heldAccess(makeMe({ global_permissions: ["settings:read"] })),
      ),
    );
    expect(withIt).toContain("settings");
    expect(entryIds(visibleSections(heldAccess(reader)))).not.toContain(
      "settings",
    );
  });

  it("shows only always-visible entries before access is known", () => {
    expect(entryIds(visibleSections(undefined))).toEqual(["home", "folders"]);
  });

  it("places Glossary right after Explorer, for any folder reader only", () => {
    const sections = visibleSections(heldAccess(editor, [editorCaps]));
    const ids = sections.map((section) => section.id);
    expect(ids.indexOf("glossary")).toBe(ids.indexOf("explorer") + 1);
    const glossary = sections.find((section) => section.id === "glossary");
    expect(glossary?.label).toBe("Glossary");
    expect(glossary?.entries.map((entry) => [entry.label, entry.to])).toEqual([
      ["Terms", "/glossary/terms"],
    ]);
    // A steward or admin who reads proposals sees it through glossary:read alone.
    expect(
      entryIds(visibleSections(heldAccess(editor, [["glossary:read"]]))),
    ).toContain("glossary-terms");
    // glossary:list is a baseline permission: holding only it (no folder read) shows nothing.
    expect(
      entryIds(visibleSections(heldAccess(editor, [["glossary:list"]]))),
    ).not.toContain("glossary-terms");
    expect(entryIds(visibleSections(heldAccess(editor)))).not.toContain(
      "glossary-terms",
    );
  });

  it("shows the Review queue only where the caller may approve terms", () => {
    // A Data steward at an Organization: reads every term there and approves proposals.
    const steward = visibleSections(
      heldAccess(editor, [
        [
          "folder:read",
          "glossary:read-approved",
          "glossary:read",
          "glossary:approve",
        ],
      ]),
    ).find((section) => section.id === "glossary");
    expect(steward?.entries.map((entry) => [entry.label, entry.to])).toEqual([
      ["Terms", "/glossary/terms"],
      ["Review queue", "/glossary/review"],
    ]);
    // An editor who proposes, and a reader, never see it.
    expect(
      entryIds(
        visibleSections(
          heldAccess(editor, [[...editorCaps, "glossary:propose"]]),
        ),
      ),
    ).not.toContain("glossary-review");
    expect(
      entryIds(visibleSections(heldAccess(editor, [editorCaps]))),
    ).not.toContain("glossary-review");
  });

  it("names the Review queue with its count and marks it current on review pages", () => {
    const review = NAV_SECTIONS.flatMap((section) => section.entries).find(
      (entry) => entry.id === "glossary-review",
    );
    if (review === undefined) throw new Error("no Review queue entry");
    expect(countedName(review, "3")).toBe("Review queue, 3 waiting");
    expect(review.useCount).toBeTypeOf("function");
    expect(isCurrent(review, "/glossary/review")).toBe(true);
    expect(isCurrent(review, "/glossary/review/v-1")).toBe(true);
    expect(isCurrent(review, "/glossary/terms")).toBe(false);
  });

  it("shows Candidates only where the caller curates the glossary", () => {
    const curator = visibleSections(
      heldAccess(editor, [
        ["folder:read", "glossary:read-approved", "glossary:curate"],
      ]),
    ).find((section) => section.id === "glossary");
    expect(curator?.entries.map((entry) => [entry.label, entry.to])).toEqual([
      ["Terms", "/glossary/terms"],
      ["Candidates", "/glossary/candidates"],
    ]);
    // An approver, a proposer and a reader without curate never see it.
    for (const caps of [
      [...editorCaps, "glossary:approve", "glossary:read"],
      [...editorCaps, "glossary:propose"],
      editorCaps,
    ])
      expect(
        entryIds(visibleSections(heldAccess(editor, [caps]))),
      ).not.toContain("glossary-candidates");
  });

  it("marks Candidates current on the queue and the evidence pages only", () => {
    const candidates = NAV_SECTIONS.flatMap((section) => section.entries).find(
      (entry) => entry.id === "glossary-candidates",
    );
    if (candidates === undefined) throw new Error("no Candidates entry");
    expect(isCurrent(candidates, "/glossary/candidates")).toBe(true);
    expect(isCurrent(candidates, "/glossary/candidates/c-1")).toBe(true);
    expect(isCurrent(candidates, "/glossary/terms")).toBe(false);
    expect(isCurrent(candidates, "/glossary/review")).toBe(false);
  });

  it("shows no count at 0 or while unknown, the number up to 99 and 99+ above", () => {
    expect(countLabel(undefined)).toBeNull();
    expect(countLabel(0)).toBeNull();
    expect(countLabel(1)).toBe("1");
    expect(countLabel(99)).toBe("99");
    expect(countLabel(100)).toBe("99+");
  });

  it("marks Terms current on every Glossary list route, and nowhere else", () => {
    const terms = NAV_SECTIONS.flatMap((section) => section.entries).find(
      (entry) => entry.id === "glossary-terms",
    );
    if (terms === undefined) throw new Error("no Terms entry");
    for (const path of [
      "/glossary/terms",
      "/glossary/terms/t-1",
      "/glossary/proposals",
      "/glossary/overdue",
      "/glossary/abbreviations",
    ])
      expect(isCurrent(terms, path), path).toBe(true);
    for (const path of ["/glossary", "/glossary/review", "/glossary/termsx"])
      expect(isCurrent(terms, path), path).toBe(false);
    expect(isCurrent({ to: "/a", activeFor: ["/b"] }, "/b/c")).toBe(true);
    expect(isCurrent({ to: "/a", activeFor: ["/b"] }, "/bc")).toBe(false);
  });

  it("marks the current entry by path prefix, and Home only exactly", () => {
    expect(isCurrent({ to: "/" }, "/")).toBe(true);
    expect(isCurrent({ to: "/" }, "/folders")).toBe(false);
    expect(isCurrent({ to: "/folders" }, "/folders/abc/contracts")).toBe(true);
    expect(isCurrent({ to: "/folders" }, "/foldersx")).toBe(false);
  });
});

describe("role and kind labels", () => {
  it("reads API role ids in sentence case", () => {
    expect(roleLabel("org_admin")).toBe("Organization admin");
    expect(roleLabel("brand_new_role")).toBe("Brand new role");
  });

  it("follows the fixed hierarchy", () => {
    expect(childKindOf("root")).toBe("organization");
    expect(childKindOf("project")).toBe("team");
    expect(childKindOf("team")).toBeNull();
  });
});

describe("countedName without a unit", () => {
  it("is the label and the count alone", () => {
    expect(countedName({ label: "Drift" }, "3")).toBe("Drift, 3");
  });
});
