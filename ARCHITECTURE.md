# Architecture

How wiki-mcp works under the hood — data flow, indexing strategy, and design choices that keep it fast and token-cheap.

---

## High-level data flow

```
┌─────────────────────────────────────────────────────────────────┐
│  YOUR LAPTOP                                                    │
│                                                                 │
│  ┌───────┐         ┌─────────┐  MCP stdio    ┌──────────────┐   │
│  │  YOU  │ ──ask──►│  AGENT  │ ─JSON-RPC───► │  wiki-mcp    │   │
│  │       │ ◄─reply─│ Claude/ │ ◄─tool result │  server.py   │   │
│  └───────┘         │ Cursor/ │               │  (Python)    │   │
│                    │ Copilot │               └──────┬───────┘   │
│                    └─────────┘                      │           │
│                                                     │           │
│                                                     ▼           │
│                                              ┌──────────────┐   │
│                                              │  wiki_index  │   │
│                                              │  (FTS5)      │   │
│                                              ├──────────────┤   │
│                                              │  wiki_writer │   │
│                                              │  (schema)    │   │
│                                              └──────┬───────┘   │
│                                                     │           │
│                          ┌──────────────────────────┼─────────┐ │
│                          ▼                          ▼         │ │
│                  ┌──────────────┐           ┌──────────────┐  │ │
│                  │ wiki.db      │           │ markdown     │  │ │
│                  │ (SQLite      │           │ vault        │  │ │
│                  │  FTS5+BM25,  │ ◄─sync──► │ (your        │  │ │
│                  │  2.2 MB)     │           │  source of   │  │ │
│                  └──────────────┘           │  truth)      │  │ │
│                                              └──────────────┘  │ │
│                                                                 │ │
└─────────────────────────────────────────────────────────────────┘
```

**Key invariant:** Markdown files are canonical. SQLite is a regenerable cache. Wipe `wiki.db` anytime — it rebuilds in ~240ms.

---

## Layer breakdown

### Layer 1 — MCP server (`server.py`)
- Wraps `wiki_index` + `wiki_writer` as MCP tools
- Uses [FastMCP](https://github.com/modelcontextprotocol/python-sdk) — auto-derives JSON schemas from Python type hints + docstrings
- Connection per process w/ `threading.RLock` (avoids startup deadlock)
- Default transport: stdio (one subprocess per agent client)

**Why MCP?** One server, many clients (Claude Code, Cursor, Copilot, Windsurf, Zed). No vendor lock-in.

### Layer 2 — Index core (`wiki_index.py`)
- SQLite FTS5 virtual table over `(title, body)` w/ porter+unicode tokenizer
- BM25 ranking built into FTS5 (C-implemented, fast)
- `notes(path PK, title, mtime, body)` — one row per `.md` file
- `links(src, dst, label)` — wikilink graph
- `tags(path, tag)` — tag index
- Triggers keep FTS in sync on insert/update/delete

**Pragmas tuned for speed:**
```sql
PRAGMA journal_mode=WAL          -- reads don't block writes
PRAGMA synchronous=NORMAL        -- fsync less aggressively
PRAGMA temp_store=MEMORY         -- temp tables in RAM
PRAGMA mmap_size=268435456       -- 256 MB mmap for hot pages
```

### Layer 3 — Writer + schema (`wiki_writer.py`)
- Lints frontmatter against `SCHEMA.md` taxonomy (auto-loaded, mtime-cached)
- Slugifies filenames from titles — kills tag drift (`auth-bypass.md` not `Auth_Bypass.MD`)
- Dedupe check on title-slug + path collision
- Auto-bumps `updated:` field on every patch
- Returns clear errors so LLM self-corrects

---

## Search query path (~12ms P50)

```
1. Agent calls  search("auth bypass", limit=5)
2. Server       → wiki_index.fts_search(conn, q, 5)
3. Query parse  → "auth"* AND "bypass"*  (prefix-match, AND-combined)
4. SQLite FTS5  → BM25 score + snippet(notes_fts, 1, '<mark>', '</mark>', ' … ', 24)
5. Top-K rows   → JSON, snippet HTML rewritten to **bold**
6. Return       → ~250 tokens to agent
```

**Why fast:**
- Inverted index, not linear scan
- Porter stemmer reduces inflections (`auth/auths/authed` → same stem)
- mmap keeps hot pages in RAM after first query
- BM25 + snippet generation done **inside SQLite** — no Python loop

---

## Write path

```
1. Agent calls  write_note(folder, title, body, type, tags, ...)
2. Slugify      title → "auth-bypass-note.md"
3. Dedupe       check file existence + title-slug across vault
4. Build FM     auto-fill created/updated dates
5. Lint         vs SCHEMA.md taxonomy + length cap + wikilink rule
6. Reject?      → return errors list, no write
7. Pass?        → write file, then incremental reindex (~5ms)
8. Return       {ok: true, path, size, lines}
```

**Lint runs against current SCHEMA.md** — edit taxonomy, next write picks it up via mtime cache invalidation.

---

## Indexing strategy

### Initial build (one-time, ~240ms for 258 notes)
- Walk `WIKI_DIR` recursively for `*.md`
- For each file: parse frontmatter → extract title, tags, wikilinks
- Bulk insert into `notes`, `tags`, `links` tables
- FTS triggers auto-populate `notes_fts`

### Incremental reindex (~5ms per write)
- Compare `path → mtime` from DB to filesystem
- Only re-read files whose mtime changed
- Single transaction batches all upserts
- FTS stays in sync via triggers

### When does it run?
- Server boot: `reindex(full=true)` once
- After every `write_note` / `update_note` / `append_section`: `reindex(full=false)`
- Manual: `reindex()` MCP tool when LLM is told "I added notes externally"
- (Optional) external cron / file watcher every 10 min

---

## Token economics

Measured against the same query "what's our auth bypass story?":

| Approach | Tokens | Latency |
|---|---|---|
| `grep -r "auth bypass" /vault` + read 3 hit files | ~15K | ~440ms |
| `wiki-mcp search()` returning 5 snippets | **~250** | **~12ms** |
| **Saving** | **60×** | **36×** |

### Why so cheap?

1. **Snippet, not body.** Default returns 24-word context per hit, not whole files.
2. **Server-side ranking.** SQLite already sorts by BM25 — agent doesn't see rejected candidates.
3. **Strict limit cap.** `limit ≤ 20`, default 5. No accidental 50-result dumps.
4. **Drill-down opt-in.** Full body only via `get_note(path)` after agent has committed.

---

## Design tradeoffs

| Chose | Skipped | Why |
|---|---|---|
| SQLite FTS5 + BM25 | Vector embeddings | Keyword good enough for code/notes. +200ms latency + 50MB model load not worth it yet. |
| Local stdio process | Cloud-hosted HTTP | Single-user, no auth complexity, no network. Add HTTP later for team deploys. |
| Read-only by default + 4 write tools | Full CRUD on day 1 | Smaller blast radius. Schema enforcement worth more than `delete_note`. |
| Schema enforced on write | Loose schema + post-hoc cleanup | Index quality stays high over time → search precision stays high. |
| Markdown source-of-truth | DB source-of-truth | Files stay in git, work w/ Obsidian/VSCode/etc, DB is rebuildable. |
| Pure Python stdlib + `mcp` | Heavy deps (LangChain, etc.) | Stays small, fast install, no version hell. |

---

## Concurrency notes

- **One SQLite connection** per server process, shared via `threading.RLock`
- WAL mode = many readers + one writer concurrently
- FastMCP routes tool calls on a thread pool — RLock matters: non-reentrant `Lock` would deadlock at startup when reindex calls `_get_idx()` recursively
- Writes are short transactions; no long-running blocks

---

## Failure modes & recovery

| Symptom | Cause | Fix |
|---|---|---|
| 0 search hits but vault has matches | `WIKI_DIR` wrong | Set absolute path, restart server |
| `database is locked` | DB browser open | Close it; or `rm wiki.db` and let it rebuild |
| Slow searches after lots of edits | Need `VACUUM` | `sqlite3 wiki.db "VACUUM"` |
| Tools don't show in agent | Client cache | Restart agent (Claude Code / Cursor) |
| `tag X not in taxonomy` | SCHEMA.md missing tag | Edit `SCHEMA.md` taxonomy section, agent retries → cache auto-invalidates |

---

## What we deliberately did NOT do

- ❌ **Embedding-based semantic search** — adds latency + complexity. Add later if FTS misses semantic queries.
- ❌ **`delete_note` tool** — bigger blast radius. User can `rm` manually + `reindex()`.
- ❌ **Multi-tenant auth** — single-user laptop tool. HTTP variant w/ OAuth comes later.
- ❌ **Streaming results** — all hits fit in one response at limit ≤ 20.
- ❌ **Caching layer above SQLite** — `mmap_size=256MB` is already the cache; LRU on top would just create invalidation bugs.

---

## Extending

Want to compose with other MCPs?

- [`mcp-atlassian`](https://github.com/sooperset/mcp-atlassian) — JIRA + Confluence read/write
- [`mcp-server-filesystem`](https://github.com/modelcontextprotocol/servers) — broader file access
- Your own connector — see `server.py` for the FastMCP pattern

The wiki search core is content-agnostic. Pointing at a different `WIKI_DIR` is the entire reconfig step. Build "Triage Wiki," "Eng Wiki," "Personal Wiki" — same engine, different vault.

---

See also: [USAGE.md](USAGE.md) for per-tool examples and LLM workflows.
