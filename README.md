# confluio

A small desktop app for getting content into Confluence Cloud, using your
email address and an [Atlassian API token](https://id.atlassian.com/manage-profile/security/api-tokens).
The sibling of [jirio](https://github.com/tmnrtn/jirio), which does the same
for Jira; the same token works for both.

- **Import Markdown** as a new page. Open a `.md` file (or drop one on the
  window), check the preview, pick the space and optionally a parent page, and
  create it. Images the file references are uploaded as page attachments.

The token is stored only if you tick *Remember token*, and then in the OS
credential store (Windows Credential Manager, macOS Keychain, Secret Service
on Linux), never in a settings file.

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
| **Title** | Suggested from the file: a front matter `title:`, else a `#` heading that opens the file, else the file name. Edit it freely. A leading `#` heading that matches the title is left out of the body, since Confluence shows the title above it. |
| **Space** | Type the space key, or **Load spaces** to pick from the ones you can see. |
| **Parent page** | Optional. Paste the parent's URL (or its id). It must be in the same space. Blank puts the page at the top of the space. |

The **Storage format** tab shows exactly what will be sent.

What converts:

| Markdown | In Confluence |
|---|---|
| Headings, paragraphs, emphasis, ~~strikethrough~~, lists, block quotes, links, rules | the same |
| Tables (GitHub style, incl. column alignment) | tables |
| Fenced or indented code | **Code Block** macro; the fence's language is kept (`sh` → `bash`, `py` → `python`, …) |
| `![alt](images/shot.png)` (relative to the `.md` file) | uploaded as an attachment and shown inline |
| `![alt](https://…)` | shown from the URL |
| YAML front matter | removed (its `title:` is used) |

Not (yet) converted:

- **Raw HTML** in the Markdown is shown as text. Confluence rejects a page
  whose markup isn't well-formed XML, and arbitrary HTML often isn't.
- **Task lists** (`- [ ]`) stay as plain list items.
- **Links to other `.md` files** are kept as written, so they won't resolve in
  Confluence.
- A page with the **same title** already in the space is refused by
  Confluence; rename and retry.

Image uploads happen after the page is created; if one fails, the page is kept
and the log says which image is missing.

## Development

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q
```

CI runs the same on every push and PR. **Build** (manual, or on a `v*` tag)
makes the Windows installer, macOS disk image and Linux binary; a tag also
publishes them as a release:

```bash
# bump __version__ in src/confluio/__init__.py and version in pyproject.toml
git tag v0.1.0 && git push origin v0.1.0
```
