# Usage Guide

Per-tool reference w/ realistic LLM prompts and what each tool returns.

> **Mental model:** *search → drill down → write*. Read tools are cheap. Write tools enforce schema. Admin tools are rarely needed.

---

## Read tools

### `search(query, limit=5)`

Ranked BM25 search across the vault. Returns snippets, not full bodies.

**LLM prompts that trigger it:**
- *"What did I write about auth bypass?"*
- *"Find anything on Jenkins CVE."*
- *"Search the wiki for WAF rate limiting."*

**Query syntax:**
- Free text → AND-prefix match: `auth bypass` matches notes w/ both stems
- `"quoted phrase"` → exact phrase
- `#tag` → tag lookup (skips FTS)

**Returns:**
```json
{
  "query": "auth bypass",
  "count": 2,
  "hits": [
    {
      "path": "Bug-Bounty/jenkins-cve.md",
      "title": "Jenkins args4j auth bypass",
      "snippet": " … pre-**auth** read-anything via @-prefix … ",
      "rank": -4.515
    }
  ]
}
```

`rank` is BM25 (more negative = better). `snippet` already has matches highlighted as `**bold**`.

---

### `get_note(path)`

Full markdown body. Use **after** `search` when you need the whole note.

**LLM prompts:**
- *"Show me the full Jenkins note."*
- *"Read the entire bug-bounty index."*

**Returns:**
```json
{
  "path": "Bug-Bounty/jenkins-cve.md",
  "size": 4827,
  "body": "---\ntitle: Jenkins args4j auth bypass\n..."
}
```

⚠️ Costs 2–20K tokens. Don't use as your first move.

---

### `backlinks(path)`

Notes that reference this note via `[[wikilink]]` syntax.

**LLM prompts:**
- *"What links to my Bug-Bounty index?"*
- *"Anywhere else that references the F5 WAF entity?"*

**Returns:**
```json
{
  "path": "entities/f5-waf.md",
  "count": 4,
  "linked_from": [
    {"path": "Bug-Bounty/_Index.md", "title": "Bug Bounty Index"},
    {"path": "Infrastructure/observability.md", "title": "Observability stack"}
  ]
}
```

Useful for graph navigation: *"this note matters to me, what else builds on it?"*

---

### `list_tags()`

All `#tags` actually used in the vault, with usage counts. Sourced from inline `#tag` mentions, not frontmatter.

**LLM prompts:**
- *"What topics are in my wiki?"*
- *"How many WAF-tagged notes do I have?"*

**Returns:**
```json
{
  "count": 32,
  "tags": [
    {"tag": "waf", "count": 24},
    {"tag": "research", "count": 18}
  ]
}
```

Different from `taxonomy()` — that returns what's *allowed*, this returns what's *used*.

---

### `taxonomy()`

Valid tags + valid types as defined in `SCHEMA.md`. Use **before picking tags** for a write.

**LLM prompts:**
- *"What tags can I use in this vault?"*
- *"What note types are valid here?"*

**Returns:**
```json
{
  "vault": "/path/to/vault",
  "schema_file": "SCHEMA.md",
  "tag_count": 31,
  "tags": ["agent", "api", "compliance", "waf", ...],
  "valid_types": ["comparison", "concept", "decision", "entity", "journal", "query", "runbook"],
  "to_add_tag": "edit SCHEMA.md taxonomy section, then re-call this tool"
}
```

Auto-loaded from `SCHEMA.md`, mtime-cached. Edit the file, next call picks it up.

---

### `stats()`

Index health snapshot.

**LLM prompts:**
- *"How many notes are indexed?"*
- *"Is the wiki index up to date?"*

**Returns:**
```json
{
  "notes": 258,
  "links": 992,
  "tags": 32,
  "db_kb": 2200,
  "db_path": "/path/to/wiki.db"
}
```

---

## Write tools (schema-enforced)

### `frontmatter_template(type)`

Get the **shape** before drafting. Returns skeleton + suggested folder + suggested tags.

**LLM prompts:**
- *"I want to write a runbook — give me the template."*
- *"Show me the structure for an entity note."*

**Returns:**
```json
{
  "ok": true,
  "type": "runbook",
  "purpose": "Step-by-step procedure to execute. Imperative voice. Verifiable.",
  "frontmatter": {
    "title": "<your title here>",
    "created": "2026-04-27",
    "updated": "2026-04-27",
    "type": "runbook",
    "tags": ["runbook", "triage", "waf"]
  },
  "suggested_folder": "Bug-Bounty",
  "skeleton_body": "# {title}\n\n## When to use\n\n## Steps\n1. \n2. \n...",
  "schema_rules": ["≥1 outbound [[wikilink]] required", "≤150 lines", ...]
}
```

**Available types:** `entity, concept, comparison, query, runbook, decision, journal`. Each has its own folder + tag suggestions + section skeleton.

---

### `lint_note(body)`

Validate a draft **without writing**. Returns errors list.

**LLM prompts:**
- *"Check this note before saving."*
- *"Will this pass the schema?"*

**Returns:**
```json
{
  "ok": false,
  "errors": [
    "missing frontmatter field: tags",
    "no [[wikilinks]] found — SCHEMA requires ≥1 outbound link",
    "tag 'made-up-tag' not in taxonomy — add to SCHEMA.md first"
  ]
}
```

Cheaper than write+rollback. Recommended every time before `write_note`.

---

### `write_note(folder, title, body, type, tags, sources?, auto_link?, overwrite=false)`

Create a new note. Auto-slugifies filename from title. Auto-builds frontmatter. Auto-reindexes.

**LLM prompts:**
- *"Save this as a runbook in Bug-Bounty."*
- *"Create a new entity note for OpenObserve."*

**Args:**
| Arg | Type | Notes |
|---|---|---|
| `folder` | str | Relative folder under vault (created if missing) |
| `title` | str | Human title; becomes H1 + slugified filename |
| `body` | str | Markdown content (H1 prepended if missing) |
| `type` | str | one of `entity\|concept\|comparison\|query\|runbook\|decision\|journal` |
| `tags` | list[str] | Must be in SCHEMA.md taxonomy |
| `sources` | list[str]? | Optional |
| `auto_link` | list[str]? | Titles to auto-add as `[[wikilinks]]` if body has none |
| `overwrite` | bool | Bypass dedupe check |

**Returns on success:**
```json
{ "ok": true, "path": "Bug-Bounty/jenkins-cve.md", "size": 4827, "lines": 92, "errors": [] }
```

**Returns on schema violation:**
```json
{ "ok": false, "error": "schema violation:\n  - tag 'foo' not in taxonomy ..." }
```

---

### `update_note(path, body?, add_tags?, bump_updated=true)`

Patch existing note. Re-lints. Bumps `updated:` field.

**LLM prompts:**
- *"Update the Jenkins note with this new info."*
- *"Add the `vulnerability` tag to that runbook."*

**Args:**
| Arg | Notes |
|---|---|
| `path` | Required, relative to vault |
| `body` | Optional new body (frontmatter preserved) |
| `add_tags` | Tags to merge into existing |
| `bump_updated` | Default `true` |

---

### `append_section(path, section_title, content)`

Append a `## Section` to an existing note. Bumps `updated:`.

**LLM prompts:**
- *"Add a 'Followup' section to that note."*
- *"Append today's findings to the journal."*

```python
append_section(
  path="Journal/2026-04-27.md",
  section_title="Discoveries",
  content="- Found new CVE in args4j\n- See [[Jenkins CVE]]"
)
```

---

## Admin

### `reindex(full=false)`

Manual rebuild. Almost never needed — write tools auto-reindex.

**When to use:**
- Files added/edited externally (Obsidian, vim, etc.)
- Suspected index corruption (`full=true` to drop+rebuild)

```json
{ "upserted": 3, "skipped": 255, "deleted": 0, "elapsed_ms": 6.2, "full": false }
```

---

## Putting it together — typical LLM workflow

### Workflow 1: Look up something
```
USER: "What did I write about Jenkins CVE-2024-23897?"

AGENT:
  1. search("jenkins CVE 2024-23897")    → 1 hit
  2. (decides snippet is enough)         → answers user with citation
```

**Total cost:** ~250 tokens.

---

### Workflow 2: Read full content
```
USER: "Read me the full F5 WAF entity."

AGENT:
  1. search("F5 WAF entity")             → finds entities/f5-waf.md
  2. get_note("entities/f5-waf.md")      → returns full body
  3. summarizes for user
```

**Total cost:** ~3K tokens (driven by note size).

---

### Workflow 3: Write a new runbook
```
USER: "Save a runbook for triaging F5 ASM events."

AGENT:
  1. taxonomy()                           → see valid tags
  2. frontmatter_template("runbook")      → get skeleton + suggested folder
  3. (drafts body using skeleton)
  4. lint_note(draft)                     → 0 errors
  5. write_note(
       folder="Bug-Bounty",
       title="F5 ASM Event Triage",
       body=draft,
       type="runbook",
       tags=["runbook", "triage", "waf"],
       auto_link=["F5 BIG-IP WAF"]
     )                                    → ✓ written, 28 lines
  6. confirms to user with path
```

**Total cost:** ~2K tokens (mostly the draft body).

---

### Workflow 4: Update existing
```
USER: "Add a Pitfalls section to that triage runbook."

AGENT:
  1. (already has path from prev turn)
  2. append_section(
       path="Bug-Bounty/f5-asm-event-triage.md",
       section_title="Pitfalls",
       content="- Don't trust the support_id alone..."
     )                                    → ✓ appended
```

**Total cost:** ~150 tokens.

---

### Workflow 5: Graph exploration
```
USER: "What other notes connect to my Bug-Bounty index?"

AGENT:
  1. backlinks("Bug-Bounty/_Index.md")    → 12 incoming links
  2. (presents them grouped by tag/folder)
```

---

## Anti-patterns

❌ **Calling `get_note` first.** Always `search` first to confirm relevance.
❌ **Asking for `limit=50`.** Pay for 5–10, drill down on the rest.
❌ **Inventing tags.** Call `taxonomy()` first; if missing, edit `SCHEMA.md`.
❌ **Skipping `lint_note`.** It's free; it stops `write_note` rejection loops.
❌ **Writing 200-line notes.** Schema caps at 150 — split into linked notes instead.

---

## Pro tips

- 🔁 Pair `search` w/ `backlinks` for graph-style exploration
- 📝 Use `frontmatter_template` even when you "know the format" — it shows the *current* taxonomy, not your stale memory
- 🔍 `#tag` queries skip FTS entirely — fastest path
- 🔗 `auto_link` saves a lot of "agent forgot wikilink" reject loops
- 🧹 Run `reindex(full=true)` once a month if you edit notes externally a lot

---

See also: [README.md](README.md) for setup, [ARCHITECTURE.md](ARCHITECTURE.md) for design rationale.
