# Local Read Adapter

Load [reader-core.md](reader-core.md), then:

1. Run the installed skill's `hooks/lib/discover.sh START_DIRECTORY`. This is
   the same bounded discovery implementation used by the hooks. Priority is
   agent-neutral: AGENTS first within the nearest valid level. Exit 3 means
   same-level conflict and deliberately returns no writeable wiki path. For a
   read-only selected-path/conflict report use `scripts/instructions.py audit
   --project START_DIRECTORY --json`. Do not reimplement the pointer parser.
2. If no wiki resolves, inspect the requested repository's `docs/wiki/` for
   a partial wiki; distinguish failed reads from missing files. Do not init
   git, provision hooks, sync instruction files or migrate on a query.
3. When `index-outline.md` exists, read it first, then read only the selected
   curated section(s) of `index.md` via `[Lstart-Lend]` ranges or
   `python3 <skill>/scripts/wiki.py index-section --wiki <wiki> --section "<heading>"`
   (`--list` lists curated sections with their bounds). When `index-outline.md`
   is absent, fall back read-only to `index.md` without writing. Read
   `schema.md` when available, then follow the shared reading contract. List
   paths with `rg --files` or the catalog tool when necessary.
   `python3 <skill>/scripts/wiki.py catalog --wiki <wiki>` prints a fresh
   inventory without writing, and `outline --wiki <wiki>` previews the outline
   without writing. A missing Python runtime does not prevent reading Markdown
   through ordinary file tools.
4. Cite local wiki pages as `[[page]]` in environments that render wikilinks;
   in ChatGPT use clickable file links or verified repository source URLs.
   Keep the read set scoped to the selected checkout. For current-state
   claims, account for local changes instead of pretending HEAD describes
   uncommitted files.

For maintenance, load `discovery-versioning.md` and the relevant operation.
For ordinary questions, neither that long reference nor telemetry is required.
