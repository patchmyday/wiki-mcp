# Wiki Schema

> Sample SCHEMA.md template. Copy to your vault root, edit the taxonomy below to match your domain, and `wiki-mcp` will auto-load it.

## Domain
Brief description of what this vault is about — domain, owner, purpose.

## Conventions
- Files: lowercase, hyphens, `.md` (e.g. `f5-waf.md`)
- Every page starts with YAML frontmatter (`title`, `created`, `updated`, `type`, `tags`, `sources`)
- Use `[[wikilinks]]` between pages — minimum 1 outbound link per page
- Body ≤150 lines; split topics that go longer

## Frontmatter
```yaml
---
title: Page Title
created: YYYY-MM-DD
updated: YYYY-MM-DD
type: entity | concept | comparison | query | runbook | decision | journal
tags: [from taxonomy below]
sources: [URLs or file references]
---
```

## Tag Taxonomy

> **Edit this section to match your domain.** wiki-mcp parses these bullets to build the allowed tag set. Adding a new tag here makes it valid on next write.

- Infrastructure: waf, f5, openobserve, hermes, api, cron, monitoring
- Security: irules, false-positive, triage, vulnerability, compliance
- AI/ML: agent, llm, model, training, prompt, skill
- Content: patchmyday, video, youtube, xiaohongshu, script
- Personal: leave, benefits, research, finance
- Meta: comparison, decision, runbook, gotcha

Rule: new tags go here first, then use them.

## Page Thresholds
- CREATE when a topic spans 2+ sessions or is central to a research effort
- UPDATE when new info arrives for existing topic
- DON'T create for one-off answers or trivial lookups
- SPLIT pages over 150 lines

## Folder Conventions (suggested)

| Folder | For |
|--------|-----|
| `entities/` | Specific tools, vendors, systems, people |
| `concepts/` | Abstract ideas, principles, techniques |
| `comparisons/` | Side-by-side analyses |
| `Research/` | Ad-hoc questions + answers |
| `Bug-Bounty/` | Runbooks, findings, methodology |
| `Infrastructure/` | Decisions, ADRs, config docs |
| `Journal/` | Time-stamped session logs |

The `frontmatter_template(type)` MCP tool returns a suggested folder per note type — these defaults align with that.
