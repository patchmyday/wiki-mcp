"""wiki_writer.py — schema-enforced write tools for wiki-mcp.

Ensures every note added/updated by an agent passes:
  • frontmatter validation (required: title, created, updated, type, tags)
  • taxonomy check (tags must be in SCHEMA.md taxonomy — auto-loaded)
  • slugified filename (lowercase, hyphens, .md)
  • minimum 1 outbound [[wikilink]] (per SCHEMA rule)
  • length cap (split at 150 lines per SCHEMA rule)
  • dedupe by title slug (avoid drift from "auth-bypass" + "AuthBypass")
"""
from __future__ import annotations
import os
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Iterable

# Fallback taxonomy if SCHEMA.md missing or unparseable
TAG_TAXONOMY_DEFAULT = {
    # Infrastructure
    "waf", "f5", "openobserve", "hermes", "api", "cron", "monitoring",
    # Security
    "irules", "false-positive", "triage", "vulnerability", "compliance",
    # AI/ML
    "agent", "llm", "model", "training", "prompt", "skill",
    # Content
    "patchmyday", "video", "youtube", "xiaohongshu", "script",
    # Personal
    "leave", "benefits", "research", "finance",
    # Meta
    "comparison", "decision", "runbook", "gotcha",
}

VALID_TYPES = {"entity", "concept", "comparison", "query", "runbook", "decision", "journal"}

WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
SLUG_RE = re.compile(r"[^a-z0-9]+")
FRONT_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)

# Cache: (vault_dir → (mtime, taxonomy_set))
_TAX_CACHE: dict[str, tuple[float, set[str]]] = {}


def load_taxonomy(vault_dir: str) -> set[str]:
    """Parse SCHEMA.md tag taxonomy. Cached by SCHEMA.md mtime.

    Recognized format (any of):
      - waf, f5, openobserve     ← comma-separated bullets
      - waf
      - `waf`                    ← inline-code wrapped also accepted

    Section detection: lines starting with `- ` AFTER a header containing 'taxonomy'
    until next H2 (`##`) or end of file.
    """
    schema_path = Path(vault_dir) / "SCHEMA.md"
    if not schema_path.is_file():
        return set(TAG_TAXONOMY_DEFAULT)

    mtime = schema_path.stat().st_mtime
    cached = _TAX_CACHE.get(vault_dir)
    if cached and cached[0] == mtime:
        return cached[1]

    text = schema_path.read_text(encoding="utf-8")
    tags: set[str] = set()

    # Find taxonomy section: header containing "taxonomy" (case-insensitive)
    lines = text.splitlines()
    in_section = False
    for line in lines:
        stripped = line.strip()
        # Detect section start
        if re.match(r"^#{1,6}\s.*taxonomy", stripped, re.IGNORECASE):
            in_section = True
            continue
        # Section ends at next header
        if in_section and stripped.startswith("#") and "taxonomy" not in stripped.lower():
            break
        if not in_section:
            continue
        # Parse bullet lines
        m = re.match(r"^[-*+]\s+(?:\*\*[^*]+\*\*:|\w[^:]*:)?\s*(.+)$", stripped)
        if m:
            payload = m.group(1)
            # Strip leading category label like "Infrastructure: " if not caught above
            for tok in re.split(r"[,;|]", payload):
                tok = tok.strip().strip("`").lstrip("#").lower()
                if tok and re.match(r"^[a-z][a-z0-9-]*$", tok):
                    tags.add(tok)

    if not tags:
        tags = set(TAG_TAXONOMY_DEFAULT)

    _TAX_CACHE[vault_dir] = (mtime, tags)
    return tags


class WriteError(Exception):
    pass


def slugify(s: str) -> str:
    s = s.strip().lower()
    s = SLUG_RE.sub("-", s)
    return s.strip("-")


def parse_frontmatter(body: str) -> tuple[dict, str]:
    """Return (fm_dict, body_without_fm). Naive YAML parse — no deps."""
    m = FRONT_RE.match(body)
    if not m:
        return {}, body
    fm = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        v = v.strip()
        if v.startswith("[") and v.endswith("]"):
            v = [x.strip() for x in v[1:-1].split(",") if x.strip()]
        fm[k.strip()] = v
    return fm, body[m.end():]


def render_frontmatter(fm: dict) -> str:
    lines = ["---"]
    for k in ("title", "created", "updated", "type", "tags", "sources"):
        if k not in fm:
            continue
        v = fm[k]
        if isinstance(v, list):
            v = "[" + ", ".join(v) + "]"
        lines.append(f"{k}: {v}")
    lines.append("---\n")
    return "\n".join(lines)


def frontmatter_template(type_: str, vault_dir: str | None = None) -> dict:
    """Return a starter frontmatter blob + suggested tags + example body for a given type.

    LLM uses this to know the shape before drafting.
    """
    if type_ not in VALID_TYPES:
        return {
            "ok": False,
            "error": f"unknown type '{type_}' — must be one of {sorted(VALID_TYPES)}",
        }

    tax = sorted(load_taxonomy(vault_dir)) if vault_dir else sorted(TAG_TAXONOMY_DEFAULT)
    today = date.today().isoformat()

    # Per-type guidance
    guidance = {
        "entity": {
            "purpose": "A specific noun-like thing: a tool, person, vendor, system. Static facts.",
            "suggested_tags": [t for t in ["waf", "f5", "openobserve", "hermes"] if t in tax][:3],
            "suggested_folder": "entities",
            "skeleton": (
                "# {title}\n\n"
                "**Type:** [vendor / tool / system / person]\n"
                "**Owner:** \n"
                "**URL:** \n\n"
                "## Overview\n\n"
                "## Key facts\n- \n\n"
                "## Related\n[[some-related-note]]\n"
            ),
        },
        "concept": {
            "purpose": "An abstract idea, principle, or technique. Reusable across contexts.",
            "suggested_tags": [t for t in ["agent", "llm", "skill", "prompt"] if t in tax][:3],
            "suggested_folder": "concepts",
            "skeleton": (
                "# {title}\n\n"
                "## What it is\n\n"
                "## Why it matters\n\n"
                "## Examples\n- \n\n"
                "## Related\n[[some-related-note]]\n"
            ),
        },
        "comparison": {
            "purpose": "Side-by-side of 2+ options w/ tradeoffs and decision criteria.",
            "suggested_tags": [t for t in ["comparison", "decision"] if t in tax],
            "suggested_folder": "comparisons",
            "skeleton": (
                "# {title}\n\n"
                "## TL;DR\nWinner: \n\n"
                "## Options\n| Aspect | A | B |\n|---|---|---|\n|  |  |  |\n\n"
                "## Decision criteria\n- \n\n"
                "## Related\n[[option-a]] · [[option-b]]\n"
            ),
        },
        "query": {
            "purpose": "An ad-hoc research question + the answer found. Time-bounded.",
            "suggested_tags": [t for t in ["research"] if t in tax],
            "suggested_folder": "Research",
            "skeleton": (
                "# {title}\n\n"
                "**Question:** \n**Asked:** {today}\n**Status:** open\n\n"
                "## Answer\n\n"
                "## Sources\n- \n\n"
                "## Related\n[[parent-topic]]\n"
            ),
        },
        "runbook": {
            "purpose": "Step-by-step procedure to execute. Imperative voice. Verifiable.",
            "suggested_tags": [t for t in ["runbook", "triage", "waf", "monitoring"] if t in tax][:3],
            "suggested_folder": "Bug-Bounty",
            "skeleton": (
                "# {title}\n\n"
                "## When to use\n\n"
                "## Steps\n1. \n2. \n3. \n\n"
                "## Verification\n\n"
                "## Pitfalls\n- \n\n"
                "## Related\n[[similar-runbook]]\n"
            ),
        },
        "decision": {
            "purpose": "ADR-style: context, options weighed, decision, consequences.",
            "suggested_tags": [t for t in ["decision"] if t in tax],
            "suggested_folder": "Infrastructure",
            "skeleton": (
                "# {title}\n\n"
                "**Date:** {today}\n**Status:** decided\n\n"
                "## Context\n\n"
                "## Options considered\n- \n\n"
                "## Decision\n\n"
                "## Consequences\n\n"
                "## Related\n[[related-decision]]\n"
            ),
        },
        "journal": {
            "purpose": "Time-stamped session log. What was done today.",
            "suggested_tags": [t for t in ["research"] if t in tax],
            "suggested_folder": "Journal",
            "skeleton": (
                "# {title}\n\n"
                "**Date:** {today}\n\n"
                "## Done\n- \n\n"
                "## Blockers\n\n"
                "## Next\n- \n\n"
                "## Related\n[[active-project]]\n"
            ),
        },
    }
    g = guidance[type_]
    return {
        "ok": True,
        "type": type_,
        "purpose": g["purpose"],
        "frontmatter": {
            "title": "<your title here>",
            "created": today,
            "updated": today,
            "type": type_,
            "tags": g["suggested_tags"],
        },
        "suggested_folder": g["suggested_folder"],
        "skeleton_body": g["skeleton"].replace("{today}", today),
        "valid_tags_count": len(tax),
        "schema_rules": [
            "≥1 outbound [[wikilink]] required",
            "≤150 lines",
            "tags must be in taxonomy",
            "H1 must match title",
        ],
    }


def lint(body: str, *, vault_dir: str | None = None,
         vault_paths: Iterable[str] | None = None,
         taxonomy: set[str] | None = None) -> list[str]:
    """Return list of errors. Empty list = passes.

    If vault_dir given, taxonomy is auto-loaded from SCHEMA.md.
    """
    errors = []
    fm, rest = parse_frontmatter(body)

    # Required fields
    for req in ("title", "created", "updated", "type", "tags"):
        if req not in fm:
            errors.append(f"missing frontmatter field: {req}")

    # Type allowlist
    if fm.get("type") and fm["type"] not in VALID_TYPES:
        errors.append(f"invalid type '{fm['type']}' — must be one of {sorted(VALID_TYPES)}")

    # Tag taxonomy (auto-loaded from SCHEMA.md if vault_dir provided)
    if taxonomy is None:
        tax = load_taxonomy(vault_dir) if vault_dir else set(TAG_TAXONOMY_DEFAULT)
    else:
        tax = taxonomy
    tags = fm.get("tags", [])
    if isinstance(tags, str):
        tags = [tags]
    for t in tags:
        t_clean = t.strip().lstrip("#")
        if t_clean and t_clean not in tax:
            errors.append(f"tag '{t_clean}' not in taxonomy — add to SCHEMA.md first")

    # Date format
    for k in ("created", "updated"):
        v = fm.get(k, "")
        if v and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(v).strip()):
            errors.append(f"{k} must be YYYY-MM-DD, got '{v}'")

    # Minimum 1 wikilink
    if not WIKILINK_RE.search(rest):
        errors.append("no [[wikilinks]] found — SCHEMA requires ≥1 outbound link")

    # Length cap
    line_count = rest.count("\n") + 1
    if line_count > 150:
        errors.append(f"body is {line_count} lines — SCHEMA caps at 150, split this")

    # Title presence
    if not re.search(r"^# .+", rest, re.MULTILINE):
        errors.append("missing H1 (`# Title`) at top of body")

    return errors


def dedupe_check(title: str, vault_dir: str, exclude_path: str | None = None) -> str | None:
    """Return existing path if a note w/ same title-slug already exists."""
    target = slugify(title)
    for p in Path(vault_dir).rglob("*.md"):
        if exclude_path and str(p.relative_to(vault_dir)) == exclude_path:
            continue
        try:
            head = p.read_text(encoding="utf-8")[:500]
        except Exception:
            continue
        fm, _ = parse_frontmatter(head)
        existing = fm.get("title", "")
        if isinstance(existing, str) and slugify(existing) == target:
            return str(p.relative_to(vault_dir))
    return None


def write_note(
    *,
    vault_dir: str,
    folder: str,
    title: str,
    body: str,
    type_: str,
    tags: list[str],
    sources: list[str] | None = None,
    auto_link: list[str] | None = None,
    overwrite: bool = False,
) -> dict:
    """Schema-enforced write. Returns {path, errors, warnings} or raises WriteError."""
    vault = Path(vault_dir)
    if not vault.is_dir():
        raise WriteError(f"vault_dir not found: {vault_dir}")

    # Slugify filename from title
    fname = f"{slugify(title)}.md"
    folder_path = vault / folder
    folder_path.mkdir(parents=True, exist_ok=True)
    target = folder_path / fname
    rel_path = str(target.relative_to(vault))

    # Dedupe check
    if not overwrite:
        # 1. exact path collision
        if target.exists():
            raise WriteError(f"file exists: {rel_path} — use overwrite=true")
        # 2. title-slug collision elsewhere in vault
        dup = dedupe_check(title, str(vault), exclude_path=rel_path)
        if dup:
            raise WriteError(f"note w/ same title-slug exists: {dup} — use overwrite=true or rename")

    # Build frontmatter
    today = date.today().isoformat()
    fm = {
        "title": title,
        "created": today,
        "updated": today,
        "type": type_,
        "tags": [t.lstrip("#") for t in tags],
    }
    if sources:
        fm["sources"] = sources

    # Auto-add wikilinks if user supplied them and body lacks them
    body_text = body
    if auto_link and not WIKILINK_RE.search(body_text):
        link_str = " ".join(f"[[{x}]]" for x in auto_link)
        body_text = body_text.rstrip() + f"\n\n## Related\n{link_str}\n"

    # Ensure H1
    if not re.search(r"^# .+", body_text, re.MULTILINE):
        body_text = f"# {title}\n\n{body_text.lstrip()}"

    full = render_frontmatter(fm) + "\n" + body_text.rstrip() + "\n"

    # Lint before write — uses SCHEMA.md taxonomy
    errors = lint(full, vault_dir=vault_dir)
    if errors:
        raise WriteError("schema violation:\n  - " + "\n  - ".join(errors))

    # Write
    target.write_text(full, encoding="utf-8")
    return {
        "path": rel_path,
        "size": len(full),
        "lines": full.count("\n"),
        "errors": [],
    }


def update_note(
    *,
    vault_dir: str,
    path: str,
    body: str | None = None,
    add_tags: list[str] | None = None,
    bump_updated: bool = True,
) -> dict:
    """Patch an existing note. Bumps `updated:` field. Lints before write."""
    vault = Path(vault_dir)
    target = vault / path
    if not target.is_file():
        raise WriteError(f"note not found: {path}")

    existing = target.read_text(encoding="utf-8")
    fm, rest = parse_frontmatter(existing)

    if body is not None:
        rest = body
        title = fm.get("title", "")
        if title and not re.search(r"^# .+", rest, re.MULTILINE):
            rest = f"# {title}\n\n{rest.lstrip()}"

    if add_tags:
        cur = fm.get("tags", [])
        if isinstance(cur, str):
            cur = [cur]
        merged = sorted(set([t.lstrip("#") for t in cur] + [t.lstrip("#") for t in add_tags]))
        fm["tags"] = merged

    if bump_updated:
        fm["updated"] = date.today().isoformat()

    full = render_frontmatter(fm) + "\n" + rest.rstrip() + "\n"

    errors = lint(full, vault_dir=vault_dir)
    if errors:
        raise WriteError("schema violation after update:\n  - " + "\n  - ".join(errors))

    target.write_text(full, encoding="utf-8")
    return {"path": path, "size": len(full), "errors": []}


def append_section(
    *,
    vault_dir: str,
    path: str,
    section_title: str,
    content: str,
) -> dict:
    """Append `## section_title\\n content` to an existing note. Bumps updated."""
    vault = Path(vault_dir)
    target = vault / path
    if not target.is_file():
        raise WriteError(f"note not found: {path}")

    existing = target.read_text(encoding="utf-8")
    fm, rest = parse_frontmatter(existing)
    fm["updated"] = date.today().isoformat()

    new_section = f"\n\n## {section_title}\n\n{content.rstrip()}\n"
    rest = rest.rstrip() + new_section

    full = render_frontmatter(fm) + "\n" + rest.rstrip() + "\n"

    errors = lint(full, vault_dir=vault_dir)
    if errors:
        raise WriteError("schema violation after append:\n  - " + "\n  - ".join(errors))

    target.write_text(full, encoding="utf-8")
    return {"path": path, "appended_lines": new_section.count("\n"), "errors": []}

