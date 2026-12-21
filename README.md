# confluio

A small desktop app for getting content into Confluence Cloud, using your
email address and an [Atlassian API token](https://id.atlassian.com/manage-profile/security/api-tokens).
The sibling of [jirio](https://github.com/tmnrtn/jirio), which does the same
for Jira; the same token works for both.

- **Import Markdown** as new pages. Add one or more `.md` files (or drop them
  on the window), check the titles and preview, pick the space and optionally
  a parent page, and create them: one page per file. Images the files
  reference are uploaded as page attachments, and links between the files
  become links between their pages.
- **Export pages** as Markdown, edit them (by hand, or with an AI assistant),
  and send them back: each exported file **updates the page it came from**,
  as a new version. Any Markdown file can also replace an existing page.
- **Save pages as PDF**, to read, print or share, with their images, panels,
  tables and code blocks.

The first time, confluio asks for your site, email and token. After that
the header shows who you're connected as; click it to change the connection.
The token is stored only if you tick *Remember the token*, and then in the OS
credential store (Windows Credential Manager, macOS Keychain, Secret Service
on Linux), never in a settings file.

confluio follows your system's light or dark appearance. **Activity** (in the
header, or Ctrl+L) lists everything it has done, with links; its count shows
warnings and errors you haven't seen yet.

## Running

From [Releases](../../releases):

| File | |
|---|---|
| `confluio-setup-<version>.exe` | **Windows installer.** Installs for you only (no admin rights needed), adds a Start Menu shortcut, optionally a desktop one, and an uninstaller in *Settings → Apps*. Installing a newer version upgrades in place. |
| `confluio-portable-<version>.exe` | Windows, single file, nothing to install (slower to start). |
| `confluio-<version>.dmg` | macOS (Apple Silicon): open it and drag confluio to Applications. |
| `confluio-linux-<version>` | Linux, single file. |

The builds are unsigned, so Windows SmartScreen ("More info → Run anyway")
and macOS Gatekeeper (right-click the app → Open) warn on first launch.

Or run from source:

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"     # Windows: .venv\Scripts\pip
.venv/bin/confluio                     # or: python -m confluio
```

## Importing Markdown

| | |
|---|---|
| **Files** | **Choose files…** / **Add files…** (Ctrl+O, several at once) or drop them on the window. They're listed, and created, in file-name order. The **×** on a row (or Delete) takes it off the list; **Clear all** empties it. |
| **Page title** | Suggested from each file: a front matter `title:`, else a `#` heading that opens the file, else the file name. Select a file to edit it. A leading `#` heading that matches the title is left out of the body, since Confluence shows the title above it. Two files can't share a title. |
| **Send to** | *A new page*, or *An existing page*: paste its URL (or id) and the file replaces that page's title and content, as a new version; it stays where it is, so space and parent don't apply. Set for files exported from Confluence (see below). Once connected, confluio shows the page's title and version, so you can check it's the right one. |
| **Space** | Where the new pages go. Your spaces load when you connect; pick one, or type a key. |
| **Under page** | Optional. Paste the parent's URL (or its id); its title is shown. It must be in the same space. Every new page in the batch goes under it; blank puts them at the top of the space. |

Each row says what will happen to its file (*New page*, *Updates v7*) and
any warning about it, such as a link to a file that isn't in the import.
Select a file to see it *As it will look*, with its title, and in *What gets
sent* exactly what goes to Confluence.

The footer says what the button will do (*Create 2 pages in ENG under Team
handbook, and update Onboarding*); pressing it (or Ctrl+Enter) asks once more
before anything is sent. Each row then shows how it went, with **Open** for
the page. A file that fails doesn't stop the rest: its row says why and the
button becomes **Retry**, sending only the files not yet sent. If the title
is already used in the space, rename the file's page, or press **Update the
page with that title instead**. **Clear sent** takes the sent files off the
list. A sent file you edit afterwards is ready to send again.

What converts:

| Markdown | In Confluence |
|---|---|
| Headings, paragraphs, emphasis, ~~strikethrough~~, lists, block quotes, links, rules | the same |
| Tables (GitHub style, incl. column alignment) | tables |
| Fenced or indented code | **Code Block** macro; the fence's language is kept (`sh` → `bash`, `py` → `python`, …) |
| `![alt](images/shot.png)` (relative to the `.md` file) | uploaded as an attachment and shown inline |
| `![alt](https://…)` | shown from the URL |
| `[text](other.md)`, when `other.md` is in the same import | a link to that file's page (any `#section` is dropped) |
| YAML front matter | removed (its `title:` is used) |
| `- [ ] to do` / `- [x] done` (every item of the list) | a task list |
| `` `<ac:…>…</ac:…>`{=confluence} ``, or a ` ```{=confluence} ` block | passed through as Confluence storage format (what an export writes for things Markdown can't express) |
| `[text](<confluence-page:KEY:Page title#anchor>)` | a link to that page (space key and anchor optional) |
| `![alt](shot.png){width=400 align=center}` | an image with those settings |

Not (yet) converted:

- **Raw HTML** in the Markdown is shown as text. Confluence rejects a page
  whose markup isn't well-formed XML, and arbitrary HTML often isn't.
- **Links to `.md` files that aren't in the import** are kept as written, so
  they won't resolve in Confluence; the log lists them.
- **Folders**: pages are created side by side under one parent, not nested to
  match the folder structure.
- A page with the **same title** already in the space is refused by
  Confluence; rename and retry.

Image uploads happen after the page is created; if one fails, the page is kept
and the log says which image is missing. When updating a page, an image whose
name and size match an attachment already on the page isn't uploaded again; a
changed one becomes a new version of that attachment.

## Exporting and updating pages

On **Export pages**, paste one or more page URLs (several at once is fine);
each is checked as you add it and shows the page's title, and a link that
isn't a page is left out. Choose a folder, leave *Save as* on **Markdown** and
press **Export**. Each page becomes `<title>.md`, with the images it shows
saved in `<title>.assets/`. With *Put the files on Import* ticked they're put
straight on the import list, each set to update its page.

Edit the files, then press **Update** on **Import Markdown**. The preview
re-reads a file whenever you select it, or come back to the window, so you
see your latest edits.

The front matter records where the file came from:

```yaml
---
title: "Release plan"
confluence_page_id: 123456
confluence_version: 7
confluence_url: https://acme.atlassian.net/wiki/spaces/ENG/pages/123456/Release+plan
---
```

- **Someone edited the page since?** If the page is no longer at the
  exported version, the update is refused so their edits aren't lost.
  Export again and redo yours, or choose *Overwrite them* on that file's row
  (confluio also warns there, once connected, that the page has moved on).
- After an update, the file's `confluence_version` moves on to the new
  version, so you can edit and update again without re-exporting.
- A file exported from one site is refused if you're connected to another:
  the same page id there is a different page.
- Change `title:` (or the title in the list) to rename the page.
- Export doesn't overwrite a file already in the folder (it may hold edits
  not yet sent) unless you tick *Replace files already there*; the page's row
  says *File already there*.

What Markdown can say is written as Markdown: headings, paragraphs,
emphasis, lists, quotes, links, code blocks, images, task lists, links to
pages, and tables with a header row and plain-text cells (column widths
aren't kept). Everything else is **kept as Confluence markup** in Pandoc's
raw syntax, so it comes back unchanged: info panels, expand sections,
layouts, mentions, status lozenges, dates, emoji, coloured or underlined
text, inline comments, merged-cell tables and other macros. Where such an
element holds ordinary content (a panel's body, a layout column, coloured
words), only its tags are raw and the content between is Markdown you can
edit:

````markdown
```{=confluence}
<ac:structured-macro ac:name="info">
<ac:rich-text-body>
```

This panel's text is **Markdown**, ask `<ac:link><ri:user ri:account-id="557058:…" /></ac:link>`{=confluence}

```{=confluence}
</ac:rich-text-body>
</ac:structured-macro>
```
````

Leave the `{=confluence}` parts as they are, or keep them well-formed XML if
you change them (a tag opened in one must be closed in another); a file
whose markup no longer fits together is refused before anything is sent.
When editing with an AI assistant, tell it so.

Each export is checked by converting it straight back: if the text wouldn't
come back the same, the log says so.

Limits: one page per file (child pages aren't exported with their parent);
images kept as Confluence markup, such as those inside a merged-cell table,
aren't downloaded, so they only work when updating the page they're on.

## Saving pages as PDF

On **Export pages**, set *Save as* to **PDF**. Each page becomes
`<title>.pdf`: the title, the version and its date, a link to the page, then
the content, with page numbers at the foot. Pages are A4, or Letter in the US
and Canada (from your system's region).

The content is what Confluence shows, as it renders the page for export, so
macros come out filled in: mentions show names, page links titles, and tables
of contents, Jira issues and the like whatever Confluence renders for them.
confluio then lays it out itself (no browser needed), and simplifies a little
on the way:

- Info, note, tip and warning panels, custom panels and code blocks are
  coloured boxes; status lozenges are coloured labels; task lists have ☐ / ☑.
- Layout columns sit side by side; tables span the page width (column widths
  set in Confluence aren't kept) and keep highlighted cells.
- Expand sections are shown open.
- Images are shrunk to fit the page if they're wider. SVG drawings (such as
  diagrams from Napkin AI) are drawn at print resolution, so they stay sharp. Images from other sites
  are fetched too, without your credentials, which only go to your Confluence
  site. One that can't be fetched shows its description instead, and the log
  says which.
- Emoji are shown as text, so how they look depends on your fonts.

As with Markdown, an existing PDF of the same name is only replaced if you tick
*Replace files already there*.

## Development

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q
```

CI runs the same on every push and PR. Every push to main is also analysed,
with test coverage, on the self-hosted SonarQube server (`sq.tmnrtn.com`,
project `tmnrtn_confluio`) by `.github/workflows/sonarqube.yml`, which runs
`scripts/sonar.sh`; locally: `op run --env-file sonar.env -- scripts/sonar.sh`. **Build** (manual, or on a `v*` tag)
makes the Windows installer, macOS disk image and Linux binary; a tag also
publishes them as a release:

```bash
# bump __version__ in src/confluio/__init__.py and version in pyproject.toml
git tag v0.5.0 && git push origin v0.5.0
```

## Licence

[MIT](LICENSE).
