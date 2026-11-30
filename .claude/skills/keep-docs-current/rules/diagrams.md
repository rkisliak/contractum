# Diagram rules

Read this before you add, change or review a diagram. Diagrams are the Mermaid sources in
`docs/diagrams/<name>.mmd`, rendered to `docs/images/diagrams/<name>.png`. Screenshots of the UI
follow their own rules in `docs/dev/screenshots.md`. The reader-facing summary and the color legend
are in `docs/dev/architecture/README.md` ("Diagram conventions"); this file is the full rule set.

`tests/repo/test_docs_diagrams.py` checks the rules marked **(checked)**. Check the rest yourself.

## 1. One pipeline

- **Render only with `bash scripts/render-diagrams.sh`** (all diagrams) or
  `bash scripts/render-diagrams.sh <name>...` (some). It needs Docker, uv and the UI packages
  (`pnpm --dir ui install --frozen-lockfile`). Never render with another tool, a browser
  extension or a newer Mermaid: every picture must come out of the same pinned image.
- **Commit the source and the PNG together.** Each PNG carries the SHA-256 of its source and the
  shared style files, so a stale PNG fails the test **(checked)**.
- **Never a live ` ```mermaid ` block** in a page **(checked)**. Live rendering clipped labels in
  some browsers.
- **Every source has a PNG, every PNG a source, and every PNG is embedded exactly once**
  **(checked)**.
- New diagram: name it `<page>-<n>.mmd` with the page's next free number.

## 2. One style

All look-and-feel lives in `docs/diagrams/style/`:

| File | Holds |
|---|---|
| `mermaid.config.json` | theme `base`, the theme colors, the font, spacing, wrapping and curves for flowcharts, sequence and state diagrams |
| `classes.mmd` | the semantic node classes, appended to every flowchart by the render script |
| `mermaid.css` | the label halo that keeps sequence text readable over lifelines, and the thin subgraph frame |

- **No colors or theme in a source** **(checked)**: no `%%{init}%%`, no `classDef`, no `style`,
  no `linkStyle`, no hex color. Change the shared files instead, and re-render every diagram.
- **Colors come from the design tokens** in `ui/src/styles/tokens.css` (light theme), never
  invented **(checked: every hex in the shared style is a token value)**. Trust the tokens the UI ships over `.claude/skills/typeui-design-system/brand.md`.
- **The font is Inter**, the UI's font, at the token sizes 16 px (nodes, actors) and 14 px
  (sequence messages and notes). The render script loads it from `ui/node_modules`, so Chromium
  measures every label with the font it draws.
- **The logo.** The render script adds the Contractum seal (`ui/public/favicon.svg`) and the Saira
  wordmark in a band below every diagram, bottom right, at one fixed size. Never draw it in a
  source, never move it, never crop it off.
- **Canvas.** White, at least 1600 px wide (800 CSS px), the diagram centered.

## 3. The node classes

Every flowchart node gets one class with `:::name` **(checked: only these names)**. A node
without a class falls back to the `service` look; give it a class anyway.

| Class | Use it for | Look (tokens) |
|---|---|---|
| `client` | people, the CLI, pipelines, SDK callers, the reader of a result | white, `heading` border |
| `gateway` | Traefik and the edge containers: `ui`, `api-docs`, `problem-responder` | `dark` fill, white text |
| `service` | the five services and the steps inside them | `brand-softer` fill, `brand` border |
| `worker` | background tasks: outbox relays, consumers, the delivery worker, schedulers, sandbox workers, one-shot jobs | `brand-soft` fill, `brand-strong` border |
| `datastore` | databases, tables, rows, volumes (draw them as cylinders `[( )]`) | `neutral-tertiary` fill, `border-control` border |
| `bus` | NATS JetStream, its streams and subjects | `warning-medium` fill, `fg-warning` border |
| `external` | systems outside the platform and development stand-ins: Entra, Graph, SMTP, webhook receivers, `mock-oidc`, `mailpit` | white, dashed `border-control` border |
| `decision` | a branch or a check, written as a question in a box (a diamond `{ }` grows large around a long question) | `neutral-secondary-soft` fill, `body` border |
| `allow` | an allowed or successful outcome | `success-soft` fill, `success` border |
| `refusal` | a refusal, an error answer or a loss | `danger-soft` fill, `border-danger` border |
| `folder` | a folder in the hierarchy | white, `brand` border |
| `muted` | out of scope or not reached (no access, nothing applies) | `neutral-secondary-soft` fill, `border-default` border, `body-subtle` text |
| `legend` | a key that explains a term or an abbreviation in the picture | white, `border-default` border, `body` text |

Sequence and state diagrams take their colors from the shared config; they use no classes.

## 4. Accuracy

- **Every box, arrow and label is true in the code** at the commit: names of services, routes,
  tables, settings, subjects, timeouts and limits. Read the code before you draw it.
- **Update the diagram in the same change** as the behaviour it shows, like any other doc.
- **Use the real names from the code** (`contracts-notices`, `/internal/v1/authz/check`) and the
  same name for the same thing in every diagram and in the page text.
- **No planning ids** (phase, plan or decision numbers) and no history ("new", "now").
- **Numbers match the text.** When a picture numbers its steps, the numbers match the numbered
  list next to it. Otherwise it has no numbers: no `autonumber` in sequence diagrams.

## 5. Readability

- **One idea per diagram.** Split a diagram that answers two questions.
- **Size limits:** at most about 15 to 20 flowchart nodes and at most 6 sequence participants.
  The rendered PNG is at most 2600 px wide (1300 CSS px) and 6000 px tall **(checked)**. Aim for
  2200 px or less, so labels stay readable when the page scales the picture to its column of about
  800 px. Split or simplify above that; move detail into the page text.
- **Short labels.** Sentence case. A node label names the thing, then at most two or three short
  lines of detail, broken with `<br/>`. Edge labels are short verb phrases ("publishes",
  "access check") or the route. Keep long lists out of boxes.
- **Direction.** Use `TB` for hierarchies, pipelines and anything tall; `LR` only when the chain
  is short. Readers start at the top left: put the caller there.
- **Minimise edge crossings.** No line hops, no edge that runs through a box or a subgraph title,
  and no long detours around the picture. When several nodes make the same call, group them in a
  subgraph and draw one labelled edge from the subgraph instead of one edge per node. Give a
  node with many edges (identity, the gateway) its own row or column so its edges do not cross.
  A cycle (an answer back to the caller) flips the layout: end with a result node instead.
- **Labels sit next to their edge.** Keep edge labels to a few words so Mermaid places them on
  the edge; a fan-out of long labels lands far from the targets. Put routes in the target box
  or in a legend instead.
- **Split by question.** "Who calls whom", "where data and events go" and "which outside
  systems" are three diagrams, not one.
- **Group with subgraphs**, and give each subgraph a direction that keeps it compact.
- **Sequence diagrams:** put internal steps in a `Note over X` instead of a self-arrow. A note
  longer than a few words spans two participants (`Note over A,B`) so it does not become a thin
  column. Break message text yourself with `<br/>` at about 20 characters per participant gap.
  Mermaid's own wrap breaks words and slugs mid-way, such as `contract:publ-ish`. Never break
  inside a slug, route or permission. Use `alt`, `opt` and `loop` for branches.
- **Solid arrows are synchronous calls; dotted arrows are asynchronous events or paths taken only
  sometimes**, such as a refusal.
- **A legend when colors or symbols carry meaning** beyond the standard classes. The legend for
  the classes is in `docs/dev/architecture/README.md`.
- **Mermaid syntax:** no semicolons in labels (they end a statement), quote labels with
  parentheses, write `&lt;` `&gt;` for angle brackets.

## 6. Look before you commit

Open every PNG you rendered, at full size, and check:

- no text or box overlaps another box, edge or label, and no label is clipped;
- no message label crosses a lifeline so that it becomes hard to read;
- edges do not cross where a different layout would avoid it;
- the layout is balanced, not one long thin strip, and readable at about 800 px wide;
- the logo sits alone in the bottom-right corner.

Fix the source and render again until every check passes.

## 7. Alt text

Every embedded picture has alt text that states what the picture shows, in one or two sentences
(the main path and its outcome), not "diagram of X". The embed is
`![<What the diagram shows>](../images/diagrams/<name>.png)`.
