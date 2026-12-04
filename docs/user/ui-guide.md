# UI guide

This guide shows how to do common tasks in the Contractum web UI, role by role. It starts with what
everyone can do and adds the tasks that each role unlocks.

The UI shows only what your roles allow. A screen, tab or button you cannot use is hidden or turned
off. The server checks every request as well, so the UI never grants more than the API does.

Roles are given per folder and apply to that folder and everything below it. To see which roles you
hold and where, open **Home**. The [roles table](../admin/first-run.md#roles) lists what each
role allows.

The UI follows your system theme (light or dark) and works on a phone.

## Everyone: readers, consumers and data engineers

### Find your way around

![Home: your account, your folder access and quick links](../images/ui/home.png)

- The navigation panel on the left holds the **Search contracts** box and the areas you can use.
  On a narrow screen, open it with the menu button in the top bar.
- **Home** shows your account, your roles in each folder, your groups and the sign-in method, plus
  links to the main areas. When you have glossary work, **Your glossary tasks** comes first: see
  [Your glossary tasks on Home](#your-glossary-tasks-on-home).
- **Subscriptions** lists the [subscriber cards](subscriptions.md) you can see. A card records which
  contracts a team depends on, so the team hears about a change before it lands.

### Find a contract

- Type part of a name into the **Search contracts** box and press Enter. The **Contracts** page
  opens with the matches.
- **Contracts** lists every contract you can see, across all folders. Filter it by text, ODCS
  status and domain.
- **Folders** shows the folder tree you can see, from Root down to the Team folders. A folder
  page has tabs for its contracts, sub-folders, templates, rule sets, subscribers and access.

### Browse the folder tree

![The folder tree from Root down to the teams, with each team's contract shown under it](../images/ui/folders.png)

- **Expand all** opens every folder in the tree. **Collapse all** closes them again and leaves only
  Root open. Each button is turned off while it would change nothing on screen.
- Tick **Show contracts in tree** to list each expanded folder's own contracts under its
  sub-folders. The box sits next to **Show archived** and is off by default. The page address keeps
  the choice, so a shared link keeps it too.
- Contracts in the tree are sorted by name. Each row shows the contract's lifecycle badge and Latest
  version after its name, such as **Latest 1.0.0**. The badge is Draft, Preview, Latest,
  Unpublished or Deprecated.
- A draft of a published contract shows **Draft** and **Latest 1.0.0**. Before the first publish,
  the row says "Not published".
- Open a contract by clicking its row, by pressing Enter on it or with the arrow button in the
  **Actions** column.
- A folder shows its first 100 contracts. A last row then opens the folder's **Contracts** tab. The
  row carries no count, because the server does not report a folder's number of contracts.
- The tree only shows contracts you can open from the **Contracts** list. A folder with no such
  contracts shows nothing under it. A folder with no sub-folders and no contracts loses its expand
  arrow once its list has loaded.
- The Folders page loads at most 2,000 folders. When it stops, a note says so. Open a folder to see
  everything inside it, including contracts in folders the tree did not load.

### A contract page

![A contract's overview: ODCS id, folder, domain, status and latest version](../images/ui/contract-overview.png)

- **Overview**: the ODCS id, folder, domain, ODCS status and the Latest version.
- **Document**: the current document.
- **Versions**: every published version with its state (Latest, Preview or Older) and its
  deprecation. Each row's menu copies the fetch URL or a curl example, downloads YAML or JSON, and
  compares the version with the Latest.
- **Diff**: the classified changes between two versions (breaking, warning or info).
- **Drafts** and **Subscribers** appear when you can read the full contract. A consumer, who reads
  published versions only, does not see them.
- **Rule sets**: the extra rule sets attached to this contract.

A version's page shows a **Meaning** list when the version binds columns to glossary terms. Each
bound column gets a chip with the term's name and version, for example "Customer ID v1.0", and its
state (**Approved**, **Superseded**, **Deprecated** or **Proposed**). Select the chip to open the
term. A term you cannot read shows **Meaning not available** and no link. Unbound columns are not
listed.

When you may edit the contract, a **Glossary updates** notice sits above the version tabs. It lists
the bound terms that moved to a newer major version or were deprecated, for example "Customer ID:
bound to v1, now v2". Review those columns and bind the current version in a new draft.

![A contract's versions with their lifecycle state and how to fetch them](../images/ui/contract-versions.png)

[Getting started](getting-started.md) shows how to fetch a version with the UI, curl or the CLI.

### Manage your account

Open the account menu, the button with your initials at the bottom of the left rail. On a narrow
screen, it sits at the right end of the top bar. The menu holds these items:

- **Account settings**: your profile, your password and your access tokens.
- **Access tokens**: tokens for scripts and the CLI.
- **Versions**: the versions of the running services.
- **Sign out**.

On **Account settings**, the **Profile** tab lets a local account change its display name and its
**Email address**. A Global admin's **Send test email** in the settings sends to that address. Clear
the field to remove the address. A Microsoft sign-in has no email field, because Microsoft manages
the name and address. The **Password** tab changes the password of a local account.

**Versions** starts with the platform version of the web app, such as "Contractum X.Y.Z". It then
lists the web UI, Identity, Contracts, Validation, Audit and API docs with their version, commit and
build time. The mail service and the gateway are not listed, because the browser cannot reach
them. A component on another version than the web app is marked **Different version**. Name
the versions when you report a problem.

## Glossary

The glossary holds the agreed business terms of the company. A term gives a business word, such as
"Customer ID", one meaning, a data type and a classification. Data stewards approve each term
before it counts as agreed.

### Find a term

1. In the navigation panel, under **Glossary**, select **Terms**.
2. Type a word into **Search terms**. The list matches names, synonyms,
   [abbreviations](#abbreviations) and meanings, and it tolerates small typos.
3. Select a term name to open its page.

![The Glossary terms list with the search box, the filters, the A-Z strip and one row per term with its type, classification, state and scope](../images/ui/glossary-terms.png)

The list is in name order. While you search, the best matches come first.

Each row shows the term name, the start of its meaning and its state, such as **Approved**. When a
search matched a synonym or an abbreviation, a third line says which one, for example "Matched
synonym “client”". The list loads 50 terms at a time: select **Load more terms** for the next
ones. It never shows a total.

To narrow the list, use the filters next to the search box:

- **State** shows approved terms by default. Choose **Deprecated** or **Any state** to see more.
  If you can read proposals, you can also choose **Proposed** or **Rejected**.
- **Classification** picks one of the four levels, from **Public** to **Restricted**.
- **PII** shows **PII only** or **No PII**.
- **Scope** picks the folder a term belongs to. **Company-wide** means the terms at Root.
- **Owner** finds a person or group: type at least two letters of the name, then pick one.

Under the filters, the A-Z strip narrows the list to terms whose name starts with one letter.
**All** removes the letter, and **#** stands for names that start with a digit or another sign. A
letter with no term you can see under the current filters is gray and cannot be selected. The
letter combines with your search and the filters.

The filters apply at once, and **Clear filters** resets them. They are part of the page address, so
you can bookmark a filtered list or send its link to a colleague. On a phone, select **Filters**
to open them, then **Show results**.

Each term carries badges with a word and an icon, so they never rely on color alone. They show the
state and the classification. **PII** marks a term that holds personal data. **Review overdue**
means the owner has not confirmed the term by its review date. On a narrow screen the type and
scope columns are left out, and on a phone the classification badges move under the term name.

### Read a term

The term page puts the meaning first. Under the name, the badges show the state, the version, the
classification and **PII** when the term holds personal data. One line names the owner, the scope
folder and the review date, for example "Owner Ada Lovelace · acme · Review by 30 Nov 2027".

A notice above the tabs appears only when it applies:

- **A change to this term is waiting for review** names the proposed version, who proposed it and
  when. **Open proposal** shows it.
- **Review overdue since** a date means the owner has not confirmed the term in time. The term stays
  usable.
- **This term is deprecated** means contracts that already use it keep working, but you should not
  use it for new columns.

![The page of the term Customer ID: its badges, the Meaning, Technical spec and Governance cards and the ODCS column as YAML](../images/ui/glossary-term.png)

The **Overview** tab has these cards:

- **Meaning**: the full meaning, the synonyms and made-up example values.
- **Technical spec**: the logical type, and the format, allowed values and unit when the term sets
  them.
- **Governance**: the classification and what it means, whether the term holds personal data, the
  owner, the scope, the review date and who approved the version. **Self-approved** marks a version
  a Global admin approved on their own proposal.
- **Related terms**: links to other terms. A related term that is not approved shows its state.
- **ODCS column**: the column the term stands for in an ODCS data contract, as YAML.

The ODCS column shows ODCS 3.2.0 by default. Select **ODCS 3.1.0** for an older contract: it has no
allowed-value list or synonyms, so the allowed values become an `invalidValues` quality check and
the synonyms are left out. The column name is a suggestion made from the term name; the contract
author picks the real one. The link under `authoritativeDefinitions` points to the term version, so
a contract keeps it. Select **Copy YAML** to copy the column.

### Act on a term

**More actions**, the button with three dots next to the term name, holds what you can do with the
term. It shows only the actions you may use:

- **Confirm still valid** moves the review date of an approved term 12 months on, without a new
  version. The owner, a member of the owner group, an approver of the term's folder and a Global
  admin see it. The **Review overdue since** notice offers the same button.
- **Copy term link** copies the stable address of the term, which ends in the major version, for
  example `/api/v1/glossary/terms/<id>/versions/2`. The address keeps answering with the newest
  minor version of that major, so you can put it in documentation or a contract.
- **Withdraw proposal** takes back the change you proposed while it waits for review.
- **Deprecate term** retires an approved term for good. You see it when you may deprecate terms in
  the term's folder. The dialog asks first, because you cannot undo it. Contracts that already use
  the term keep resolving and show a warning, and no one can use it for new columns. A deprecated
  term is never deleted.

### Compare term versions

The **Versions** tab lists the versions of a term, newest first. Each row shows the version, the
kind of change, the state, who proposed it, who decided and when. **Breaking change** means the
type, format, unit, allowed values, classification or personal data flag changed. **Minor change**
covers the name, meaning, synonyms, examples, related terms and owner, unless the approver raised
it to breaking. A rejected proposal shows
the reason on a second line.

A rejected or withdrawn proposal never became a released version, so it reads "Based on 1.1", the
version it would have changed. If you can read proposals, you also see the waiting, rejected and
withdrawn ones. Everyone else sees the approved versions.

Two badges mark a decision that needs a second look. **Self-approved** means a Global admin
approved their own proposal. **Classification lowered** means the change lowers the classification
or turns off the personal data flag.

To compare two versions:

1. On the **Versions** tab, choose a version in **From** and another in **To**.
2. Select **Compare versions**.

The comparison lists only the fields that changed. In a list, such as the synonyms, each value only
one version has is marked **Added** or **Removed**. The page address keeps both versions, so you
can send the comparison to a colleague. **Open proposal** on a waiting change opens the same
comparison, or its review page if you may approve it. With only one version there is nothing to
compare, so the compare bar is not shown.

### See who changed a term

The **History** tab lists every change to a term, newest first: when, who, what they did and the
details. The details name the version, the kind of change, the fields that changed and the new
review date. They carry the same **Self-approved** and **Classification lowered** badges as the
versions. The history never shows example values.

You see the **History** tab when you may read proposals in the term's folder. Editors, admins and
the people who approve terms there see it. Readers do not.

### See where a term is used

The **Where used** tab lists the published contracts that bind the term. Each row names the
contract, its newest version that binds the term and the bound columns, and links that version.
**Older versions** links earlier versions that bound the term too. **Load more contracts** shows
the next page. You see only the contracts you can read, and the tab shows no total. With none, it
says "No contract you can see uses this term".

### Propose a term

Editors, admins and the people who approve terms can propose a new term. Everyone else does not see
the **Propose term** button.

1. In the navigation panel, under **Glossary**, select **Terms**, then **Propose term**.
2. Fill in the **Meaning**, **Technical spec** and **Governance** sections.
3. Select **Submit for review**.

![The Propose a term form with a name, meaning and synonym filled in, next to the live ODCS column preview](../images/ui/glossary-propose.png)

The name, meaning, logical type, classification, personal data (PII) flag and owner are required.
The other fields are optional. The classification and the PII flag have no default, so you choose
them on purpose. The owner starts as you; you can pick another person or a group instead. The scope
folder decides who can see the term and who approves it, and **Root** means company-wide. When you
can propose in only one folder, the form picks it for you.

Examples must be made-up values. Never paste real customer data: everyone who can read the term
sees them.

If you submit with a required field empty, a message at the top of the form names each field to
fix. Select a name to jump to that field.

While you type a name, the form looks for terms you can see with the same or a similar name or
synonym. **Similar terms already exist** lists up to five of them, with their scope, their state and
why they match, such as "Same name in acme". Select a name to open that term in a new tab and keep
your form. One folder chain, which is a folder with the folders above and below it, holds only one
approved term per name or synonym. When an approved term in the chain already uses the name, the
name field says so: choose another name, or propose a change to that term instead.

The **ODCS column preview** shows the column your term becomes in a contract, and it changes as you
type. The review date is set when someone approves the term: 12 months later, unless the approver
picks another date. After you submit, the term page opens. The term is **Proposed** until someone
approves it. If you leave the form with changes you have not submitted, it asks first.

### Propose a change

To change an approved term, open its page and select **Propose change**. You see the button when
you may propose terms in the term's folder.

The form opens with the current values. The scope folder cannot change. Edit what you need, then
select **Submit change for review**, or **Back to term** to leave without a proposal.

After each edit, the form shows what the change becomes, for example "Expected: minor change, new
version 2.2." or "Expected: breaking change, new version 3.0, because the logical type changed." A
change to the type, format, unit, allowed values, classification or personal data flag is
breaking. Everything else is minor. This is a hint: the approver may raise a minor change to
breaking, but never lower it. Only a Global admin can approve a lower classification.

A term has at most one change waiting for review. If one is already waiting, the form says so when
you submit, and your edits stay in the form. Renaming a term is a minor change, and the new name
must not be taken in the folder chain.

### Import terms

If you approve glossary terms in a folder, or you are a Global admin, you can propose a whole list
of terms from one file. Everyone else does not see **Import terms**. On a phone, you find it in the
**More actions** menu.

1. On a Glossary page, select **Import terms**.
2. Pick the **Scope folder**. Every term in the file is proposed in that folder.
3. Choose a **CSV or JSON file**, then select **Check file**.
4. When the check finds no errors, select **Import** with the number of terms, for example
   **Import 12 terms**.

**Download CSV template** and **Download JSON template** give you a file to start from, with one
example term. A CSV file has a header row, and list columns such as synonyms separate their values
with `|`. A JSON file is an array of terms. In both, the owner is a username, an e-mail address or
a group name.

The check writes nothing. It counts the rows that are ready, have errors or have warnings. **Rows
with errors** names each row, its term name, the column and what to fix. **Rows with warnings**
lists terms you can see that resemble a row's name. A warning does not block the import.

The import is all or nothing: one row with an error stops the whole file. Fix the rows in your
file, select **Choose another file**, then check it again. A file the check cannot read gets a
message that points you to the templates.

Every imported term becomes a proposal. Nothing is approved by import: an approver reviews each
term in the review queue, as for a term proposed through the form. After the import, the proposals
tab opens with the new terms.

### Follow your proposals

The Glossary pages have tabs under the title. **Terms** and **Abbreviations** are always there.
**Review overdue** appears when you may propose or approve terms, and **My proposals** when you may
propose terms. On a phone the tabs scroll sideways, and the current one is always in view.

The proposals tab lists every term and change you proposed, newest first. Each row shows the term,
**New term** or the version the change applies to, the kind of change, the scope, the state and the
date of the last update. The state is **Proposed**, **Approved**, **Rejected** or **Withdrawn**. A
rejected proposal shows the reason under its state, in full. On a phone, the state and the reason
sit under the term name.

The menu at the end of a row, **Actions for** the term name, offers what you can still do:

- **Withdraw proposal** takes back a proposal that is still waiting. Confirm with **Withdraw
  proposal**, or keep it with **Keep proposal**. It leaves the review queue, and you can propose the
  term again later.
- **Propose again** opens the form filled in with the values of a rejected proposal. Change what the
  reason asks for, then submit it again.

A row with nothing left to do has no menu.

### Keep terms current

Every approved term has a review date. When it passes, the term shows **Review overdue**, but it
stays usable. **Review overdue** lists the terms you own, yourself or through a group, and the
terms in folders where you approve terms, most overdue first. Each row shows the scope, the owner,
the review date and the number of days since it passed.

To keep a term that is still right, select **Confirm still valid** in its row. The dialog says
that no new version is created and names the next review date, 12 months from today. Select
**Confirm still valid** to move the date, or **Keep current date** to leave it. The term's owner, a
member of the owner group, an approver of its folder and a Global admin may confirm it. If the term
needs a change instead, open the row menu and select **Propose change**.

### Abbreviations

Column names often use short forms, such as `cust` for customer or `amt` for amount. Search and
matching expand them, so a search for "cust id" finds "Customer ID". The **Abbreviations** tab lists
the short forms they read. Each row shows the abbreviation, the word it stands for, its source and
who added it.

- **Built-in** abbreviations, such as `qty` for quantity, apply everywhere. Nobody can change them.
- Each organization can add its own. They apply only to the terms of that organization, and other
  organizations never see them. If you work in a team and cannot open the organization's folder,
  its rows show **Organization** as their source.

When you can read more than one organization, pick one in **Organization**. The tab then shows the
built-in list and the list of that organization. **Search abbreviations** finds a short form or the
word it stands for.

People who approve glossary terms in an organization, and Global admins, keep its list:

1. Select **Add abbreviation**.
2. Type the **Abbreviation** as it appears in column names: 1 to 12 lowercase letters or digits.
3. Type the one word it **Stands for**, then select **Add abbreviation**.

To take an abbreviation out, select the bin icon in its row and confirm with **Remove
abbreviation**. Search changes at once for the terms of that organization. Everyone else reads the
lists but sees no buttons.

### Your glossary tasks on Home

When something in the glossary needs you, **Home** shows **Your glossary tasks** above your account
summary. It holds only the cards that have something to show. With nothing to show, the section is
left out:

- **Updates on your proposals** lists the decisions on your proposals from the last 30 days. An
  update reads, for example, "Customer ID 1.1 was approved by Ada Lovelace on 30 Nov 2026." A
  rejection gives its reason. **Open proposal** shows the decision. Select the cross next to an
  update to dismiss it.
- **Terms waiting for your review** lists up to five proposals you may approve, with the kind of
  change, the scope and how long each has waited. **Open review queue** shows them all, with their
  number, up to **99+**.
- **Terms overdue for review** lists up to five terms you own or approve whose review date has
  passed, each with **Confirm still valid**. **See all overdue terms** opens **Review overdue**.
- **Glossary updates** lists the contracts you may edit whose bound terms moved to a newer major
  version or were deprecated, with each term and its versions. Select a contract to open it.
  **Load more** shows the next page.

Glossary updates appear in the app only. Contractum sends no e-mail about them. **Quick links** on
**Home** also link to the **Glossary** when you can read terms.

### Which terms you see

You see the approved terms of every folder you can read. You also see the terms of the folders
above them, up to the company-wide terms at Root. Their scope reads **Company-wide** for a term at
Root, and **Folder you cannot see** for a folder above yours that you cannot open. A term you
cannot see opens the same "does not exist" page as a term that does not exist.

Terms are not listed on folder pages. The folder of a term only decides who can see it and who
approves it.

### Make glossary binding mandatory in a folder

A folder's **Glossary** tab shows whether contracts in the folder must bind their columns to
glossary terms. You see it when you can read the folder's approved terms. **Applies here** names
each active level, the folder that set it and its date. A level reads **Warns until** a date while
publishing still works with a warning, then **Enforced**. **Set on this folder** shows the folder's own level.

| Level | What it asks for |
|-------|------------------|
| Off | No folder rule. A column whose name matches an approved term only gets a suggestion. |
| Matching columns | A column whose name matches an approved term's name or synonym must be bound. |
| Every column | Every column must be bound or marked intentionally not bound. |

If you may set the level, pick one and select **Save level**. A new level warns first and blocks
publishing once its grace period ends. A folder can only make the rule stricter: a level weaker
than the one set above is turned off, with "Set at *folder name*; lower folders can only be
stricter". Select **Off** to remove the folder's own level, so it only inherits.

### Candidate terms

A candidate term is a column name that keeps coming back across contracts. Contractum finds
candidates for the people who curate the glossary. A candidate is never an active term. Nothing
binds to it and nobody approves it until a curator promotes it to a proposal.

Contractum looks at the column names and types of published contracts and of uploaded table lists.
It never reads data values. Columns with the same meaning, such as `customer_id` and `cust_id`,
form one candidate when their names are alike after short forms are expanded and their types fit
together. A candidate needs at least two sources. Generic names such as `id` or `name` never form a
candidate.

**Glossary** > **Candidates** in the menu opens the list. It shows only when you curate the
glossary somewhere. Each row shows the candidate's name, its inferred type, up to five of the column
names behind it and its state. Pick **Open**, **Dismissed**, **Promoted** or **Merged** to change
the list, and use **Search candidates** to find a name. **Show more candidates** loads the next
page. The list shows no total.

Select a candidate to open its evidence page. **About this candidate** shows the inferred type, the
organization and the matching keys. **Evidence** lists each column behind the candidate with its
type, its description and its folder. **Open contract** opens the Latest version of the contract
the column comes from. An upload row shows the name of its table.

You see only the evidence you are allowed to read: columns of contracts you can read, and uploads
in folders where you curate the glossary. A candidate with no evidence you can read is not listed,
and its page reads "does not exist".

#### Upload a candidate source

A candidate source is a list of tables and columns from outside Contractum, such as a database
catalog. **Upload source** at the top of the candidates list opens the upload. It shows only when
you curate the glossary somewhere.

1. Pick the folder the columns belong to. The list offers only folders where you curate the
   glossary. The columns count as evidence for the organization of that folder.
2. Choose the file. Contractum accepts three formats:
   - a catalog export from `contractum catalog export`, the SDK command that reads the column
     names and types of a live database (see
     [Export a catalog for the glossary](sdk-cli.md#export-a-catalog-for-the-glossary))
   - a JSON array of objects with `table`, `column` and `type`
   - a CSV file with the header `table,column,type`
3. Contractum checks the file at once and stores nothing yet. The check counts the rows of the
   file and the rows that are ready. **Rows with errors** lists each problem by row and field.
4. **Upload** shows only when the check finds no errors. Fix the file and pick **Choose another
   file** to check it again.

Contractum keeps only the table, the column and the type. It reads column comments and nullability
but drops them, and a file never carries data values. A cell that starts with `=`, `+`, `-`, `@`, a
tab or a carriage return is refused, so a spreadsheet can never run it as a formula. A file can
hold up to 1 MiB and 5,000 columns. A newer upload of the same table replaces the older columns.
New candidates appear after the next detection pass, not at once.

#### Decide on a candidate

The stewards of the candidate's organization, and a Global admin, decide on an open candidate from
its page. Anyone else who sees the candidate finds the actions turned off, with a note that only the
organization's stewards can act. Contractum checks every decision again when you send it.

- **Fix meaning** in the **Meaning** card sets the name, definition and logical type the term should
  get. Each part is optional and stays "Not set" until you fill it in. **Save meaning** keeps them
  with the candidate. Nothing is published, and the values fill in the form when you promote the
  candidate.
- **Merge into…** moves the columns of this candidate to another open candidate of the same
  organization, for two candidates that mean the same thing. Search for the other candidate, pick
  it and select **Merge**. Its page opens, and the merged candidate leaves the list.
- **Promote…** turns the candidate into a new term proposal. The form of
  [Propose a term](#propose-a-term) opens, filled in from the fixed meaning, or from the candidate's
  name and inferred type. A column name longer than the 120 characters a term name takes is cut to
  that length. Pick a folder of the candidate's organization where you curate the glossary,
  complete the required fields and select **Promote to proposed term**. The new term's
  page opens and shows it as **Proposed**. It waits in the [review queue](#see-what-waits-for-you)
  like any other proposal: nothing is approved or bound by the promotion. If an approved term in
  the same folder chain already uses the name, the **Name** field says so and the candidate stays
  open.
- **Dismiss** closes a candidate that is not a term. Write a reason for the other stewards, up to
  500 characters. A dismissed candidate stays dismissed: the same columns never bring it back as a
  new candidate.

A closed candidate shows no actions. Its page says whether it was dismissed, merged or promoted.

## Glossary approvers: the review queue

The admin of an organization, project or team, or a Global admin, gives the **Data steward** role
at a folder, on the folder's **Access** tab. The role approves and rejects the glossary terms
proposed in that folder and below. It also reads every contract there, can
[import terms](#import-terms) from a file and, at an organization, keeps its
[abbreviations](#abbreviations). A Global admin approves everywhere.

### See what waits for you

If you may approve terms anywhere, the navigation panel shows **Review queue** under **Glossary**.
A count beside it gives the number of proposals waiting for you, up to **99+**. With nothing to
review, it shows no count. When the navigation panel is closed, a dot on the **Glossary** icon in
the rail says that proposals are waiting. The count refreshes every minute and when you come back
to the window.

**Review queue** lists the waiting proposals, oldest first. Each row shows:

- The term name, then **New term** or the version the change applies to.
- The kind of change, **Breaking change** or **Minor change**.
- The flags, if any. **Your proposal** marks a Global admin's own proposal. **Classification
  lowered** marks a change that lowers the classification or turns off the personal data flag.
- The scope, who proposed it and how long it has waited. Point at the waiting time to see the full
  date.

On a phone the list keeps the proposal and the waiting time, with the badges under the name.
You never see your own proposals in the queue unless you are a Global admin.

### Review a proposal

Select a term name in the queue to open its review page. Warnings come first, and only when they
apply:

- **You proposed this change**: a Global admin may approve their own proposal, and the approval is
  flagged in the audit log.
- **This lowers the classification** names the old and new level, and the personal data flag if
  the change turns it off. Only a Global admin can approve such a change, and the approval is always
  flagged. Anyone else who reviews it sees **Approve version** turned off, with the reason on hover
  or focus, and can still reject it.
- On your own proposal, if you are not a Global admin, a notice says another approver must decide
  it, and the page shows no buttons.

![The review page of a breaking change to the term Order total: the changed unit, who proposed it, and the Reject proposal and Approve version buttons](../images/ui/glossary-review.png)

The **Changes** card compares the proposal with the approved version, field by field. A new term
shows its values in the **Proposed term** card instead. The **Proposal** card names who proposed it,
when, its scope and the kind of change the server computed, with the reason, such as "Breaking: the
unit changed". **Similar terms** lists visible terms with a similar name or synonym; each link opens
in a new tab, so you keep your place. A proposal that is already decided shows who approved or
rejected it and when, instead of the buttons.

### Approve or reject

Select **Approve version** to open the approval:

- **Change type** starts at the kind of change the server computed. You can raise a minor change to
  breaking, never lower a breaking one. A new term has no change type: it becomes version 1.0.
- **Review by** is the date the owner must confirm the term again, 12 months from today by default.
- When the approval is flagged, the dialog says so and the button reads **Approve and flag**.
- **Contracts you can see that this affects** previews the Latest contracts the change touches. A
  breaking change lists the columns bound to the current major version. New names or synonyms list
  the unbound columns that would newly match. **Show more** checks more contracts. With none, it
  says "No contract you can see is affected". The preview never holds **Approve version** back.

Select **Reject proposal** to reject it. The reason is required, up to 1,000 characters, and the
proposer reads it, so say what to change. After either decision you return to the queue.

If the dialog says someone already decided the proposal, select **Reload proposal** to see the
result. Approving and rejecting need an interactive sign-in to the web app: an access token or an
API key cannot decide a proposal. The server checks every decision again, so a button the page
shows never lets you do more than your role allows.

## Editors: write and publish contracts

Team editors, project editors, the admins of a team, project or organization and Global admins can
also create, edit and publish contracts.

### Create a contract

1. Choose **New contract** on **Home** or on the **Contracts** page.
2. Pick the folder, a name and the ODCS id.
3. Pick how to start: **ODCS starter**, **Blank document**, **From a template**,
   **From another contract** or **Upload a file**.
4. Write the document in YAML or JSON. Contractum stores it byte for byte, exactly as written.

![New contract: folder picker, ways to start, and an ODCS contract written in YAML](../images/ui/new-contract-yaml.png)

### Edit and publish a draft

Open the contract's **Drafts** tab and a draft. The draft editor toolbar has these buttons:

- **Save draft**: stores the draft and shows the advisory validation findings.
- **Validate draft**: checks the draft against the ODCS JSON Schema and every rule set that applies
  to the folder. With unsaved changes, the button reads **Save and validate**.
- **Publish**: opens the publish dialog. Save first.
- **Glossary**: opens the glossary panel beside the editor. See
  [Insert a column from the glossary](#insert-a-column-from-the-glossary).
- **Compare with Latest** and **Discard draft**.
- **Download buffer** and **Expand editor**, the two icon buttons at the end of the row: save the
  text in the editor as a file, or open the editor full screen.

![The draft editor with Save draft, Validate draft, Publish, Compare with Latest, Glossary, Discard draft and the Download buffer and Expand editor icons above the document and its findings](../images/ui/draft-editor.png)

A new version above the Latest is published as a Preview. Promote it from the **Versions** tab to
make it the Latest.

A released version, such as 1.2.0, needs `status: active` in the document. A prerelease, such as
1.2.0-rc.1, can keep `status: draft` and gets a warning:

- When the saved document does not say `status: active`, the warning is the first thing in the
  publish dialog. For a released version, **Publish** stays turned off.
- **Change status to active** rewrites only the `status` value in the editor. A note under the
  toolbar then asks you to review the change, save, then publish. The note goes away once you save.
  A document with no `status` needs it added by hand.
- For a prerelease, tick **Publish with status: draft anyway** to turn on **Publish**.
- After the publish, the **Versions** tab notice says when the document's status was not `active`.
  While the Latest document's status is not `active`, the contract header shows a warning badge,
  such as **Status: draft**, beside **Latest 1.0.0**.

If a breaking change needs a new major version, the editor says so and names the smallest version
that passes.

Each finding shows the rule, its message and where in the document it applies. A contract that has
a blocking finding cannot be published. [Writing rules](writing-rules.md) explains findings and
when they block.

### Insert a column from the glossary

The glossary panel lets you add a column that follows an agreed business term, without leaving the
draft. You find it in the page editor and in the full-screen editor. On a screen narrower than
1024 px it opens as a drawer.

1. Put the cursor where the column belongs: on a column, or inside a schema object.
2. Choose **Glossary** in the toolbar.
3. Search for the term. The list shows the terms you can see, with their meaning, logical type and
   classification.
4. Choose a term to read its meaning, logical type, format, classification, owner, allowed values
   and unit. **Links version** names the major version the column will point to.
5. Choose **Insert column**. The column goes right after the column under the cursor, or at the end
   of the schema object that holds the cursor.

The editor marks the draft as unsaved. Save the draft to keep the column. One undo removes it.

The inserted column has the term's name in snake case, its logical type, meaning, classification
and a glossary link. The link is an `authoritativeDefinitions` entry with `type: glossary` and the
term's version URL. Allowed values become an `enum` list in an ODCS v3.2.0 draft, and a `quality`
check with `invalidValues` in an ODCS v3.1.0 draft. Only the inserted text changes: the rest of
the document keeps its bytes, comments and formatting.

To link a column you already wrote, put the cursor on it and choose **Link to this column**. The
panel names the column under the cursor. Linking adds the glossary link and only the term keys the
column lacks. The column name and the keys you wrote stay as they are.

A button is turned off when its edit cannot be made safely, and the panel says why. For example:

- The draft does not parse, or its `apiVersion` is not v3.1.0 or v3.2.0.
- The cursor is not inside a schema object, or not on a column.
- The column is already linked to a term.
- That part of the draft is written in flow style (`{ ... }`).

Switch the list from **Approved** to **Proposed** to use a term that waits for approval. The panel
then warns that the term is not approved yet. A draft may still link to it, but its meaning can
change before an approver accepts it. The list shows only the proposals you may read.

#### Propose a missing term from the editor

When no term fits, choose **Propose missing term** in the panel. The term form from
[Propose a term](#propose-a-term) opens in a dialog over the draft. The name starts as your search
text, and the scope starts as the contract's folder when you may propose there.

Choose **Submit for review**. The dialog closes, the draft stays open and unchanged, and the panel
selects the new term in the **Proposed** list. **Insert column** and **Link to this column** are
then one click away, under the not-approved warning. **Discard proposal** closes the dialog
without a proposal.

You see the button only where you may propose a term in at least one folder.

### Glossary hints in the editor

While you edit a draft, the editor compares your columns with the glossary. A hint is a yellow
warning on the line and a row with the source **Glossary** in the findings below the editor. Hints
show before any validation and stay current while older validation results are greyed out.

Hints are warnings only. They never block **Save draft**, **Validate draft** or **Publish**. The
hints use only the terms you may read in the contract's folder and the folders above it. They appear
when you pause typing, and a draft that does not parse keeps its last hints.

| Hint | When it shows |
|------|---------------|
| Looks like a term | A column without a glossary link has the name, a synonym or an abbreviation of a term. A proposed term is marked as not approved yet. Link the column if it means the same. |
| Differs from its term | A linked column writes a logical type, format, classification or allowed values that differ from the linked term version. A field the column does not write is not compared. |
| Not approved yet | The linked term is a proposal. Its meaning can still change. |
| Deprecated | The linked term is deprecated. Link a current term instead. |
| Not available to you | The link points to a term you cannot read, or to a version that was never approved. The hint names no term. |
| Outside this contract's folders | The linked term lives in a folder that is not the contract's folder or above it. |

Allowed values are compared as a set, in the `enum` list of an ODCS v3.2.0 draft and in the
`invalidValues` quality check of an ODCS v3.1.0 draft. A draft with more than 1,000 column names or
1,000 term links gets one info row that says the rest were not checked.

Hover over the name of a linked column to read its term's name, version, state and meaning. Hover
over a column that looks like a term to read that term's meaning.

While you type a column name, the editor suggests terms after two characters. The list shows
approved terms first, then proposed terms. Accepting a suggestion writes the term's name in snake
case and opens the glossary panel with the term selected, so **Link to this column** is one click
away.

### Mark a column intentionally not bound

When a folder asks for glossary bindings, the draft check reports a column without a term as
**glossary-binding-required**, or as **glossary-binding-suggested** when a term matches but no
rule applies. If no term fits the column, select **Mark intentionally not bound** on that finding.
Enter the reason and confirm. The editor adds one `customProperties` entry to the column, with the
property `glossaryBinding`, the value `intentionallyUnbound` and your reason as its description.
It changes nothing else in the document, and **Undo** removes it. Save the draft to keep it.

The action shows only while the findings belong to the current text. After an edit, check the
draft again first. A column the editor cannot change safely, such as one written in flow style, keeps the
finding: add the entry by hand.

### Manage published versions

On the **Versions** tab, open the menu of a version row. Editors can also choose
**Promote to Latest**, **Deprecate version** (with a sunset date), **Unpublish version** and
**Republish version**.

## Policy Managers: rule sets and templates

The Policy Manager role is given at a folder and covers everything below it. It reads contract
metadata but not contract content.

A contract you can see as metadata only opens with a notice. It has no **Document**, **Drafts**,
**Versions**, **Diff** or **Subscribers** tab, and a link to one of those tabs shows the same
notice. Facts taken from the contract content (domain, tags, ODCS apiVersion) read
"Not available at your access level", because they are hidden, not empty.

![The rule set editor with a rule's JSONPath target and CEL condition](../images/ui/rule-set-editor.png)

- **Rule sets** lists the rule sets you can read. A rule set page has four tabs:
  - **Draft**: the rule list and a form for the selected rule. The form holds the key,
    description, target, condition, severity, match, **If none match**, message, and pass and fail
    fixtures. **Check draft** runs the full check. **Publish version** freezes the draft as the
    next version. **Edit draft as JSON** replaces the whole draft at once.
  - **Versions**: every published version.
  - **Rollout**: the switch that makes the set mandatory for its folder and everything below. For
    each version, it shows when the version starts to block publishes. **Enforce now** makes a
    warning version block at once.
  - **Impact**: a dry run of a version, or of the draft, against the published contracts in scope.
- **Dry runs** shows which published contracts a rule-set version would block if it applied now.
- **Drift** lists published contracts whose Latest no longer passes the mandatory rules in force,
  or will not once a warning version starts to block. Organization admins see it too.
- **Templates** lists contract templates. Policy Managers create, publish and deprecate them;
  editors start new contracts from them.

[Writing rules](writing-rules.md) explains rules, rule sets and rollout in detail.

## Administrators: access, accounts, settings and audit

Organization, project and team admins manage their own part of the tree. A Global admin manages
everything.

- **Access** (a folder's tab): the grants made at this folder, **Grant access** to a user, group or
  service account, and your own effective access. Organization and Team folders also have a switch
  that blocks inherited access. It never stops mandatory rule sets. The role list includes
  **Data steward**: someone who reviews and approves glossary terms in the folder and below, and
  reads every contract there. [Glossary approvers](#glossary-approvers-the-review-queue) describes their
  review queue.
- **Users**: local users (create one with an initial password) and registered Entra users.
- **Groups**: local groups and registered Entra groups, with their members.
- **Service accounts**: accounts for pipelines, with up to two active keys each, so you can rotate a
  key without downtime.
- **Access tokens** (admin view): every personal access token, with revoke.
- **Audit log**: every change, contract document read and access refusal you are allowed to see,
  filtered by time, person, category and object. Open an event to see its details and changes.
  Global admins and readers, and the admins of an organization, project or team, see the audit log
  of their part of the tree.

![The audit log with filters and one row per event](../images/ui/audit.png)

### Settings

**Settings** is for a Global admin. It has one tab per settings section, such as **Entra**,
**Notifications**, **Mail**, **Governance**, **Sign-in & security** and **Platform**, with export
and import.

![The Mail settings tab: the active setup with its delivery method, source, server, last test and last send, the Send test email button, the SMTP or Microsoft Graph choice and the start of the SMTP server form](../images/ui/settings-mail.png)

- The **Mail** tab shows how Contractum sends email and where that setup comes from. It lets you
  switch between SMTP and Microsoft Graph and send a test email to your own address. Only a Global
  admin sees it.
- When mail goes through Microsoft Graph, the sender address on the **Notifications** tab is not
  used. A note there links to the **Mail** tab.
- When the Graph client secret nears its expiry date, a Global admin sees a notice above every
  Administration page, with a link to the **Mail** tab. From 30 to 8 days left, the notice warns
  you, and you can dismiss it until the browser session ends. From 7 days left, and after the date,
  it turns red and stays.

The administrator guides cover setup: [first run](../admin/first-run.md),
[Entra setup](../admin/entra-setup.md) and [settings](../admin/settings.md).
