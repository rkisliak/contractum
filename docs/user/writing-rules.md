# Writing rules

This page is for Policy Managers. It shows how to write rules that check contracts, test them, roll
them out and read their results. Reference sections at the end list every rule field, variable,
helper function and error code.

A rule is data, not code. It names the parts of a contract to look at (a JSONPath **target**) and a
true or false test for each part (a CEL **condition**). Nobody can upload a script, and a rule
cannot read files, call the network or loop forever.

To write rules, you need the **Policy Manager** role on a folder. It covers that folder and every
folder below it. Global admins can do the same everywhere.

## Write and test a rule

A rule lives in a rule set, a named group of rules held by one folder. A rule set has one editable
draft and numbered, immutable versions.

1. Open the folder that should hold the rule set, then its **Rule sets** tab, and choose
   **Create rule set**. The name must be unique in the folder.
2. On the rule set's **Draft** tab, choose **Add rule**. Fill in **Key**, **Description**,
   **Target (JSONPath)**, **Condition (CEL)**, **Severity**, **Match**, **If none match** and
   **Message**. The [rule fields](#rule-fields) table explains each one.
3. In **Pass fixtures (JSON)** and **Fail fixtures (JSON)**, add at least one example document that
   must pass and one that must fail. Add fixtures for both shapes of an optional field: with the
   field and without it.
4. Choose **Add rule to draft**. Saving never fails because of a bad rule: the draft is saved and
   the check report shows any problem.
5. Choose **Check draft** to run the full check again. Fix every problem it lists.
6. Choose **Publish version** (the button names the next version number). Contractum checks the
   draft and freezes exactly the checked content as that version.

If the check fails, no version is published, and the report shows which rule failed and why. The
[checks before publish](#checks-before-publish) section lists what is checked.

The same draft can be sent as JSON or YAML to `PUT /api/v1/validation/rule-sets/{rule_set_id}/draft`.
**Edit draft as JSON** on the **Draft** tab replaces the whole draft at once.

### Keep the target narrow

Prefer a narrow target and a local condition. Select tables with `$.schema[*]` or columns with
`$.schema[*].properties[*]`, then test `this`.

A condition that loops over the whole contract from `$` can run out of its budget on a large
contract. The check before publish runs every rule against a large made-up contract and refuses a
rule that would run out there.

### Guard against missing fields

In CEL, reading a field that does not exist is an **error**, not `false`. For example,
`this.description != ''` on a column without a description gives the error `no_such_key`. An error
is its own outcome. It never counts as a pass, and in a rule that can block, an error blocks too.

So check first, then test:

- `has(this.description)` before you read `this.description`;
- `type(this.tags) == list` before you loop over `this.tags`;
- `previous == null || ...` before you read `previous`;
- `!(x in refs.elements) || refs.elements[x] != 'not_found'` before a map lookup.

### Retire a version

A published version never changes, and a rule set with a published version cannot be deleted. To
retire a version, deprecate it. A deprecated version keeps working where contracts already use it,
but nobody can newly attach it to a contract.

## Examples

These examples come from the rules that ship with Contractum and from its tests.

### A column marked as a partition key needs its position

From the platform rule set `odcs-consistency`. Every check is guarded, so a column without
`partitioned` passes.

```yaml
dsl_version: cel-2
rules:
  - key: partition-key-position
    description: A partitioned property declares its partitionKeyPosition.
    target: "$.schema[*].properties[*]"
    condition: >-
      (type(this) == map && has(this.partitioned) && type(this.partitioned) == bool && this.partitioned)
      ? (has(this.partitionKeyPosition) && type(this.partitionKeyPosition) == int
      && this.partitionKeyPosition >= 1)
      : true
    severity: warning
    message: A partitioned property has no partitionKeyPosition.
    fixtures:
      pass:
        - document:
            schema:
              - name: events
                properties:
                  - {name: day, partitioned: true, partitionKeyPosition: 1}
        - document:
            schema:
              - name: events
                properties:
                  - {name: day}
      fail:
        - document:
            schema:
              - name: events
                properties:
                  - {name: day, partitioned: true}
```

### Logical and physical types fit together

Also from `odcs-consistency`. It uses the `dc.type_coherent` helper and only judges columns that
declare both types.

```yaml
dsl_version: cel-2
rules:
  - key: logical-physical-coherent
    description: The logicalType and the physicalType of a property do not clearly disagree.
    target: "$.schema[*].properties[*]"
    condition: >-
      (type(this) == map && has(this.logicalType) && type(this.logicalType) == string
      && has(this.physicalType) && type(this.physicalType) == string)
      ? dc.type_coherent(this.logicalType, this.physicalType)
      : true
    severity: warning
    message: The logicalType and the physicalType of a property do not fit together.
    fixtures:
      pass:
        - document:
            schema:
              - name: orders
                properties:
                  - {name: id, logicalType: integer, physicalType: BIGINT}
      fail:
        - document:
            schema:
              - name: orders
                properties:
                  - {name: id, logicalType: integer, physicalType: VARCHAR(10)}
```

### A column bound to a PII term is classified restricted

A rule about glossary bindings reads [`refs.terms`](#glossary-term-facts). This one walks the
bindings of each column and, when a bound term says `pii: true`, asks for
`classification: restricted`. A column without bindings, a link that is not a term binding and a
term the platform could not look up all pass.

```yaml
dsl_version: cel-2
rules:
  - key: pii-term-needs-restricted
    description: A column bound to a PII glossary term is classified restricted.
    target: "$.schema[*]..properties[?@.authoritativeDefinitions]"
    condition: >-
      (type(this) == map && has(this.authoritativeDefinitions)
      && type(this.authoritativeDefinitions) == list)
      ? this.authoritativeDefinitions.all(d,
      !(type(d) == map && has(d.url) && type(d.url) == string && d.url in refs.terms)
      || cel.bind(f, refs.terms[d.url],
      !(type(f) == map && has(f.pii) && f.pii == true)
      || (has(this.classification) && this.classification == 'restricted')))
      : true
    severity: error
    message: A column bound to a PII glossary term must be classified restricted.
    fixtures:
      pass:
        - document:
            schema:
              - name: customers
                properties:
                  - name: email
                    classification: restricted
                    authoritativeDefinitions:
                      - {type: glossary, url: "https://dc.example/api/v1/glossary/terms/0198c001-0000-7000-8000-000000000002/versions/3"}
          refs:
            terms:
              "https://dc.example/api/v1/glossary/terms/0198c001-0000-7000-8000-000000000002/versions/3": {state: approved, pii: true}
        - document:
            schema:
              - name: customers
                properties:
                  - name: email
                    authoritativeDefinitions:
                      - {type: glossary, url: "https://dc.example/api/v1/glossary/terms/0198c001-0000-7000-8000-000000000002/versions/3"}
          refs:
            terms:
              "https://dc.example/api/v1/glossary/terms/0198c001-0000-7000-8000-000000000002/versions/3": {state: unverifiable}
      fail:
        - document:
            schema:
              - name: customers
                properties:
                  - name: email
                    classification: confidential
                    authoritativeDefinitions:
                      - {type: glossary, url: "https://dc.example/api/v1/glossary/terms/0198c001-0000-7000-8000-000000000002/versions/3"}
          refs:
            terms:
              "https://dc.example/api/v1/glossary/terms/0198c001-0000-7000-8000-000000000002/versions/3": {state: approved, pii: true}
```

The target reaches nested columns too, which is where the platform reads bindings from, and
selects only columns with `authoritativeDefinitions`. Reading `refs` costs time on every column a
rule checks, so skip the columns that cannot have a binding. A fixture gives the facts in
`refs.terms`, keyed by the same URL as the binding. A rule that reads only `refs.terms` needs no
other `refs` map in its fixtures.

### No breaking changes at all

Every contract already needs a new major version for a breaking change (see
[Findings and the report](#findings-and-the-report)). This stricter rule refuses breaking changes
even with a new major version. A fail fixture can carry a `previous` document; the platform works
out the `changes` between the two.

```yaml
dsl_version: cel-2
rules:
  - key: no-breaking
    target: "$"
    condition: "changes.all(c, c['class'] != 'breaking')"
    severity: error
    message: A published contract must not break its consumers.
    fixtures:
      pass:
        - document:
            schema:
              - name: orders
                properties: [{name: id}, {name: name}]
      fail:
        - document:
            schema:
              - name: orders
                properties: [{name: id}]
          previous:
            schema:
              - name: orders
                properties: [{name: id}, {name: name}]
```

## Apply a rule set down the folder tree

A rule set applies to a contract in one of two ways:

- **Mandatory.** Turn on the switch on the rule set's **Rollout** tab. A mandatory set applies to
  every contract in its folder and in every folder below it. Nothing below can remove, pause or
  weaken it, and blocking inherited access on a folder does not stop it.
- **Attached.** A contract editor can attach extra published rule sets to one contract from the
  contract's **Rule sets** tab. A contract can use only rule sets from its own folder, a folder
  above it or the platform. Attaching can add rules, never remove a mandatory one.

The [platform rule sets](#platform-rule-sets) apply to every contract on top of these.

### Warn first, then block

A mandatory version does not block at once. It warns first:

1. When you make a set mandatory, or publish a new version of a mandatory set, that version gets a
   start date: now plus the grace period. A Global admin sets the grace period under
   **Settings > Governance**. The default is 14 days; 0 blocks at once.
2. Until that date, the version runs and reports its findings as warnings. It never blocks.
3. From that date, its `error` findings block publishes.

While a newer version is still in its grace period, the older enforced version keeps blocking. The
newer one is reported next to it. The **Rollout** tab shows each version's start date.
**Enforce now** makes a warning version block at once.

## Check the impact before you enforce

Before you make a set mandatory or publish a new version, check what it would do to the contracts
that already exist:

- The rule set's **Impact** tab, or **Dry runs** in the navigation, runs a rule-set version or the
  draft as if it were enforced now. It checks the Latest version of every published contract in
  scope. It counts the contracts that would fail, error or pass, and lists the failing ones with
  rule keys and locations.
- **Drift** lists published contracts whose Latest no longer passes the mandatory versions that
  apply now (drifted). It also lists those that will not pass once a warning version starts to
  block (at risk).

Nothing is stored and nobody is notified. You see only the contracts your access allows.

## Findings and the report

Every check returns a report. Editors see it in the draft editor. The report a version was published
with is kept for good and shown with the version.

Each rule ends as **pass**, **fail** or **error**. Fails and errors become findings. A finding
shows these items:

- the rule set and version, the rule key, the severity and your message;
- the location in the document, as a JSON Pointer such as `/schema/0/properties/1`;
- whether it blocks, and for an error, its [error code](#error-codes).

A finding **blocks** only when its rule has severity `error` and its rule set is enforced. A
mandatory version past its start date is enforced, and so is a set attached to the contract.

- Warnings, info findings and anything from a version in its grace period never block.
- A Global admin, or a Policy Manager at Root, can pause a platform rule set. A paused set still
  reports its findings but never blocks.
- A contract can be published only when it matches the ODCS schema and has no blocking finding.

The platform adds its own findings too. The most common one is `semver-breaking-change`: a breaking
change, such as a removed or renamed column, needs a new major version. The finding names the
smallest version that passes, for example `2.0.0`.

## Rule fields

| Field | What it does |
|-------|--------------|
| `key` | A stable name inside the rule set: lowercase letters, digits and dashes, starting with a letter, at most 63 characters (for example `pii-needs-classification`). |
| `description` | Optional notes for other authors. |
| `target` | A JSONPath that selects the nodes to check. The default is `$`, the whole document. |
| `condition` | A CEL expression. It must return `true` for a node to pass. |
| `severity` | `error`, `warning` or `info`. Only `error` can block a publish. |
| `message` | The fixed text people see when the rule fails, 1 to 500 characters. It cannot include values from the document. |
| `match` | `each` (the default): every selected node must pass, and each failing node is its own finding. `any`: at least one node must pass. |
| `on_empty` | What happens when the target selects nothing: `pass` (the default) or `fail`. |
| `fixtures` | Example documents under `pass` and `fail`. At least one must pass and at least one must fail. They prove the rule does what you mean before it can be published. |

Each fixture holds a `document`. In a `cel-2` rule set, a fixture can also hold a `previous`
document and `refs` facts.

A rule set also has a `dsl_version`. New rule sets use `cel-2`. The older `cel-1` exists only so
that old published versions keep working exactly as before.

## Targets

Targets use standard JSONPath (RFC 9535). Common targets for ODCS contracts:

| Target | Selects |
|--------|---------|
| `$` | the whole contract |
| `$.schema[*]` | every table (ODCS schema object) |
| `$.schema[*].properties[*]` | every column (ODCS property) |

- A target that selects nothing is not an error; `on_empty` decides.
- A target may select at most 10,000 nodes by default. When the condition reads the whole
  `contract` or `previous` document, the limit is 100.
- The JSONPath `match()` and `search()` functions are not allowed. Use CEL `matches()` for regular
  expressions.

## Conditions

Conditions are written in CEL (Common Expression Language), a small language for true or false
tests. It includes the standard CEL functions plus the string, list, math, optional and `cel.bind`
extensions. Regular expressions (`matches()`) use RE2, so they cannot hang.

### Variables

| Variable | Value |
|----------|-------|
| `this` | the node the target selected |
| `contract` | the whole contract document |
| `ctx` | the folder the contract is in: `ctx.folder_kind` (`root`, `organization`, `project` or `team`), `ctx.folder_path` and `ctx.organization_id` |

`cel-2` rules can also use these variables:

| Variable | Value |
|----------|-------|
| `ctx.operation` | `"save"` when a draft is saved or checked, `"publish"` at the publish gate |
| `previous` | the previous published version of the contract, or `null` on a first publish |
| `changes` | the list of classified changes since `previous`. Each change is a map with `code`, `class` (`breaking`, `warning` or `info`), `element_kind`, `path`, `pointer_before`, `pointer_after`, `attribute`, `before` and `after`. The list is empty on a first publish. |
| `refs` | reference facts that the platform looks up before the rules run: the maps `elements`, `servers`, `contracts`, `principals`, `teams` and `terms`. Each value is `found`, `not_found` or `unverifiable`. Only `not_found` should fail a rule. `refs.terms` is different: see [Glossary term facts](#glossary-term-facts). |

### Glossary term facts

`refs.terms` has one entry for each column binding of the contract. The key is the binding URL as
the document writes it. The value is a map:

- `state`: `approved`, `superseded` (an older major of the term), `deprecated`, `proposed` (a term
  that was never approved), `not_found` (an unknown term, or a term outside the contract's folder
  and the folders above it) or `unverifiable` (the platform could not look the term up).
- For `approved`, `superseded` and `deprecated` only: `term_id`, `major`, `version` (the exact
  version the binding resolved to, for example `"2.3"`), `logical_type`, `format`, `unit`,
  `classification`, `pii` and `allowed_values`. `format` and `unit` can be `null`.

The facts never carry the term's meaning, examples or synonyms. Only `not_found` should fail a
rule; treat `unverifiable` as unknown, never as a failure. A draft save can see `unverifiable` when
the glossary lookup fails or the facts are too large to send. A publish never does: it stops with
an error instead. Guard optional fields with `has()`:

```cel
refs.terms.all(u, refs.terms[u].state != 'not_found')
```

For a complete rule with fixtures, see
[A column bound to a PII term is classified restricted](#a-column-bound-to-a-pii-term-is-classified-restricted).

### Helper functions

`cel-2` rules can call one platform helper:

- `dc.type_coherent(logicalType, physicalType)` returns `false` only when the two types disagree
  without doubt, for example a logical `integer` with a physical `VARCHAR(10)`. It returns `true`
  for any type it does not know.

## Checks before publish

The check before publish runs these steps for each rule:

- **Size limits**: by default, a condition of at most 2,048 bytes, a target of at most 512
  characters and at most 200 rules per set.
- **Compile**: the condition compiles and returns true or false, and the target is valid JSONPath.
- **Fixtures**: each `pass` fixture passes and each `fail` fixture fails. Each kind needs at least
  one fixture and allows at most 5 by default, each at most 64 KiB.
- **Scale test**: the rule runs against a large made-up contract of 100 tables with 100 columns
  each. A rule that runs out of time, memory or budget there would fail on real contracts, so the
  check refuses it.

## Platform rule sets

Contractum ships platform rule sets that apply to every contract: `odcs-structural`,
`odcs-consistency`, `odcs-references`, `odcs-publication` and `odcs-glossary`. Every check also
runs the official ODCS JSON Schema first. A schema violation always blocks.

`odcs-publication` checks the document's ODCS `status` when you publish:

- A released version needs `status: active`. A released version has no prerelease part, for
  example `"1.2.0"`. Any other status, or no status, is the `error` finding
  `released-status-active`.
- A prerelease version, for example `"1.2.0-rc.1"`, publishes as a Preview with `draft` or
  `proposed`. It gets the warning `published-status-active`.

The `released-status-active` rule follows the grace period: it warns first, then blocks.

`odcs-glossary` checks each column and array `items` node bound to a glossary term, with the facts
in [`refs.terms`](#glossary-term-facts):

| Rule | Severity | Fails when |
|------|----------|------------|
| `term-binding-resolves` | error | the binding resolves to no term version in the contract's folder or the folders above it |
| `bound-column-conforms` | error | the column's `logicalType`, `logicalTypeOptions.format`, `unit` custom property or allowed values differ from the term version, or its `classification` is weaker (`public` < `internal` < `confidential` < `restricted`) |
| `term-binding-current` | warning | the term is deprecated, or the binding names an older major |
| `term-binding-proposed` | warning | the term has never been approved |

A binding sits on a column or on the `items` of an array column, at any depth. Each rule has a
twin with the suffix `-items`, such as `term-binding-resolves-items`, with the same severity and
the same check for bindings on array `items`.

The allowed values are the `enum` values on ODCS 3.2 and the `invalidValues` quality entry's
`validValues` on ODCS 3.1, as the field picker writes them. A key the term leaves empty is not
compared. A binding the platform could not look up never fails these rules. The set warns first,
then blocks, like the others.

## Error codes

When a rule cannot run to the end, its finding carries one of these codes:

| Code | Meaning | What to do |
|------|---------|------------|
| `no_such_key` | The condition read a field that does not exist. | Guard with `has(...)`. |
| `type_error` | An operator got a value of the wrong type. | Guard with `type(x) == ...`. |
| `invalid_argument` | A function got an invalid argument. | Check the inputs. |
| `not_boolean` | The condition did not return true or false. | Make it return a boolean. |
| `budget_exceeded` | The condition looped too much. | Narrow the target so each node does less work. |
| `memory_exceeded` | The rule used too much memory. | Simplify the rule. |
| `timeout` | The rule ran too long. | Simplify it; avoid scanning `contract` from every node. |
| `run_budget_exceeded` | The whole check ran out of time before this rule. | Retry. If it repeats, tell your administrator. |
| `too_many_matches` | The target selected more nodes than allowed. | Narrow the target. |
| `target_error` | The target could not run on this document, for example because the document nests too deeply. | Check the document's shape. |
| `engine_error` | An unexpected engine error. | Tell your administrator. |
| `unresolvable_rule_set` | An attached rule set cannot be found or is not visible from the contract's folder. | Fix or detach the attachment. |

## More detail

The [validation and rules architecture page](../dev/architecture/04-validation-and-rules.md) covers
the sandbox, the limits and the internals. The [HTTP API reference](reference/http-api.md) lists the
rule-set routes and their permissions.
