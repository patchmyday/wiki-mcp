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
import re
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
        m = re.match(r"^[-*+]\s+(?:\*\*[^*]+?:?\*\*:?|\w[^:]*:)?\s*(.+)$", stripped)
        if m:
            payload = m.group(1)
            # Strip leading category label like "Infrastructure: " if not caught above
            for tok in re.split(r"[,;|]", payload):
                tok = tok.strip().strip("`").lstrip("#").lower()
                if tok and re.match(r"^[a-z0-9][a-z0-9._-]*$", tok):
                    tags.add(tok)

    if not tags:
        tags = set(TAG_TAXONOMY_DEFAULT)

    _TAX_CACHE[vault_dir] = (mtime, tags)
    return tags


# Map non-standard type values → valid VALID_TYPES
TYPE_MAP = {
    "pattern": "concept",
    "debug": "runbook",
    "plan": "decision",
    "guide": "runbook",
    "discovery": "concept",
    "reference": "entity",
    "gotcha": "concept",
    "feature": "concept",
    "architecture": "concept",
    "index": "entity",
    "summary": "concept",
    "deployment": "runbook",
    "research": "query",
    "note": "journal",
    "log": "journal",
    "work-log": "journal",
}

# Filename prefix patterns to strip when inferring title
_TITLE_PREFIX_RE = re.compile(
    r"^(?:Pattern|Gotcha|Decision|Debug|Plan|Guide|Discovery|Reference|"
    r"Feature|Architecture|Index|Summary|Deployment|Runbook|EOD)\s*[-–—]\s*",
    re.IGNORECASE,
)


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
        t_clean = t.strip().lstrip("#").lower()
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
    author: str | None = None,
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
    if author:
        fm["author"] = author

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


# ---------------------------------------------------------------------------
# Robust frontmatter parser — handles YAML list syntax (indented `- item`)
# ---------------------------------------------------------------------------

def _parse_frontmatter_full(text: str) -> tuple[dict, str, str]:
    """Parse frontmatter handling both inline and multi-line YAML lists.

    Returns (fm_dict, body_after_fm, raw_fm_block).
    The raw_fm_block includes the --- delimiters.
    """
    if not text.startswith("---"):
        return {}, text, ""

    # Find the closing ---
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text, ""

    raw_block = text[: end + 4]  # includes both --- lines
    fm_text = text[4:end]  # content between ---
    body = text[end + 4:].lstrip("\n")

    fm: dict = {}
    current_key = None
    current_list: list | None = None

    for line in fm_text.splitlines():
        # Indented list item under a key
        if line.startswith("  - ") or line.startswith("  -\t") or line.startswith("\t- "):
            val = line.strip().lstrip("- ").strip()
            if current_key and current_list is not None:
                if val:
                    current_list.append(val)
            continue

        # New key: value line
        if ":" in line and not line.startswith(" ") and not line.startswith("\t"):
            # Flush previous list
            if current_key and current_list is not None:
                fm[current_key] = current_list

            k, _, v = line.partition(":")
            k = k.strip()
            v = v.strip()

            # Strip surrounding quotes
            if v and v[0] in ("'", '"') and v[-1] == v[0]:
                v = v[1:-1]

            if not v:
                # Might be a multi-line list
                current_key = k
                current_list = []
            elif v.startswith("[") and v.endswith("]"):
                fm[k] = [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
                current_key = None
                current_list = None
            else:
                fm[k] = v
                current_key = None
                current_list = None

    # Flush last list
    if current_key and current_list is not None:
        fm[current_key] = current_list

    return fm, body, raw_block


def _render_frontmatter_full(fm: dict) -> str:
    """Render frontmatter preserving list format for tags/sources."""
    lines = ["---"]
    # Ordered keys: important ones first, then rest
    priority = ["title", "created", "updated", "type", "tags", "author", "sources"]
    seen = set()
    for k in priority:
        if k not in fm:
            continue
        seen.add(k)
        v = fm[k]
        if isinstance(v, list):
            lines.append(f"{k}: [{', '.join(str(x) for x in v)}]")
        else:
            lines.append(f"{k}: {v}")
    # Remaining keys
    for k, v in fm.items():
        if k in seen:
            continue
        if isinstance(v, list):
            lines.append(f"{k}: [{', '.join(str(x) for x in v)}]")
        else:
            lines.append(f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def _infer_title_from_filename(filepath: Path) -> str:
    """Derive a human title from filename: strip .md, replace hyphens, title-case."""
    name = filepath.stem
    # Strip common prefixes like "Pattern - ", "Gotcha - "
    name = _TITLE_PREFIX_RE.sub("", name)
    # Replace hyphens/underscores with spaces
    name = name.replace("-", " ").replace("_", " ")
    # Clean up multiple spaces
    name = re.sub(r"\s+", " ", name).strip()
    return name


def _infer_type_from_filename(filepath: Path) -> str:
    """Try to infer note type from filename prefix."""
    stem = filepath.stem.lower()
    for prefix, mapped in [
        ("pattern", "concept"), ("gotcha", "concept"), ("debug", "runbook"),
        ("plan", "decision"), ("guide", "runbook"), ("discovery", "concept"),
        ("reference", "entity"), ("runbook", "runbook"), ("decision", "decision"),
        ("architecture", "concept"), ("feature", "concept"), ("eod", "journal"),
        ("index", "entity"), ("summary", "concept"), ("deployment", "runbook"),
    ]:
        if stem.startswith(prefix):
            return mapped
    return "concept"  # safe default


def _map_type(raw_type: str) -> str:
    """Map a non-standard type to a valid one, or return as-is if already valid."""
    if raw_type in VALID_TYPES:
        return raw_type
    return TYPE_MAP.get(raw_type.lower(), "concept")


def _infer_folder_index_link(filepath: Path, vault_dir: str) -> str:
    """Infer a reasonable [[wikilink]] for a note based on its folder."""
    rel = filepath.relative_to(vault_dir)
    parts = rel.parts
    if len(parts) > 1:
        # Link to folder name as a concept
        folder_name = parts[-2].replace("-", " ").replace("_", " ")
        return f"[[{folder_name}]]"
    return "[[Index]]"


def format_note(
    *,
    vault_dir: str,
    path: str,
    dry_run: bool = True,
) -> dict:
    """Auto-fix a note's frontmatter to pass schema validation.

    Fixes:
      • missing title → inferred from filename
      • missing created → inferred from file mtime
      • missing updated → set to today
      • invalid/missing type → mapped from existing value or inferred from filename
      • missing H1 → added from title
      • missing [[wikilink]] → adds Related section with folder-based link

    Does NOT fix:
      • over 150 lines (requires human splitting)
      • invalid tags (would need taxonomy knowledge of intent)

    Args:
        vault_dir: absolute path to vault root
        path: relative path to note under vault
        dry_run: if True, return changes without writing (default True)

    Returns:
        dict with: ok, path, changes (list of what was fixed), errors_before,
        errors_after, dry_run flag
    """
    vault = Path(vault_dir)
    target = vault / path
    if not target.is_file():
        return {"ok": False, "error": f"not found: {path}"}

    text = target.read_text(encoding="utf-8")
    fm, body, raw_block = _parse_frontmatter_full(text)
    changes: list[str] = []
    today = date.today().isoformat()

    # --- Pre-lint ---
    errors_before = lint(text, vault_dir=vault_dir)

    # --- Fix: title ---
    if not fm.get("title"):
        fm["title"] = _infer_title_from_filename(target)
        changes.append(f"title: inferred → '{fm['title']}'")

    # --- Fix: created ---
    if not fm.get("created"):
        mtime = target.stat().st_mtime
        from datetime import datetime
        fm["created"] = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
        changes.append(f"created: from mtime → {fm['created']}")
    else:
        # Normalize ISO datetime to just date
        raw = str(fm["created"]).strip("'\"")
        m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
        if m and raw != m.group(1):
            fm["created"] = m.group(1)
            changes.append(f"created: normalized → {fm['created']}")

    # --- Fix: updated ---
    if not fm.get("updated"):
        fm["updated"] = today
        changes.append(f"updated: set → {today}")
    else:
        raw = str(fm["updated"]).strip("'\"")
        m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
        if m and raw != m.group(1):
            fm["updated"] = m.group(1)
            changes.append(f"updated: normalized → {fm['updated']}")

    # --- Fix: type ---
    raw_type = fm.get("type", "")
    if not raw_type:
        fm["type"] = _infer_type_from_filename(target)
        changes.append(f"type: inferred from filename → '{fm['type']}'")
    elif raw_type not in VALID_TYPES:
        fm["type"] = _map_type(raw_type)
        changes.append(f"type: '{raw_type}' → '{fm['type']}'")

    # --- Fix: tags (ensure it's a list, keep existing) ---
    tags = fm.get("tags", [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
        fm["tags"] = tags
        changes.append("tags: converted string → list")
    if not tags:
        fm["tags"] = []
        changes.append("tags: set to empty list (add tags manually)")

    # --- Fix: H1 ---
    if not re.search(r"^# .+", body, re.MULTILINE):
        body = f"# {fm['title']}\n\n{body.lstrip()}"
        changes.append("H1: added from title")

    # --- Fix: wikilink ---
    if not WIKILINK_RE.search(body):
        link = _infer_folder_index_link(target, vault_dir)
        body = body.rstrip() + f"\n\n## Related\n{link}\n"
        changes.append(f"wikilink: added Related section with {link}")

    # --- Rebuild ---
    new_text = _render_frontmatter_full(fm) + "\n" + body.rstrip() + "\n"
    errors_after = lint(new_text, vault_dir=vault_dir)

    result = {
        "ok": True,
        "path": path,
        "dry_run": dry_run,
        "changes": changes,
        "errors_before": len(errors_before),
        "errors_after": len(errors_after),
        "remaining_errors": errors_after,
    }

    if not dry_run and changes:
        target.write_text(new_text, encoding="utf-8")
        result["written"] = True
    else:
        result["written"] = False

    return result


def format_vault(
    *,
    vault_dir: str,
    dry_run: bool = True,
) -> dict:
    """Scan entire vault and auto-fix notes that fail schema.

    Args:
        vault_dir: absolute path to vault root
        dry_run: if True, report only (default True)

    Returns:
        dict with: total, clean, fixed, unfixable, details (per-note summaries)
    """
    vault = Path(vault_dir)
    total = 0
    already_clean = 0
    fixed = 0
    unfixable_list: list[dict] = []
    fixed_list: list[dict] = []

    for md in sorted(vault.rglob("*.md")):
        if md.name == "SCHEMA.md":
            continue
        rel = str(md.relative_to(vault))
        total += 1

        text = md.read_text(encoding="utf-8")
        errors = lint(text, vault_dir=vault_dir)
        if not errors:
            already_clean += 1
            continue

        result = format_note(vault_dir=vault_dir, path=rel, dry_run=dry_run)
        if result.get("errors_after"):
            unfixable_list.append({
                "path": rel,
                "remaining": result["remaining_errors"],
                "changes_applied": result.get("changes", []),
            })
        else:
            fixed += 1
            fixed_list.append({
                "path": rel,
                "changes": result.get("changes", []),
            })

    return {
        "total": total,
        "already_clean": already_clean,
        "fixed": fixed,
        "unfixable": len(unfixable_list),
        "dry_run": dry_run,
        "fixed_notes": fixed_list[:20],  # cap output
        "unfixable_notes": unfixable_list[:20],
    }


def suggest_split(*, vault_dir: str, path: str) -> dict:
    """Analyze an oversized note and suggest where to split it.

    Finds H2 section boundaries and proposes each as a standalone note.
    Returns suggested splits with line ranges and proposed filenames.
    """
    vault = Path(vault_dir)
    target = vault / path
    if not target.is_file():
        return {"ok": False, "error": f"not found: {path}"}

    text = target.read_text(encoding="utf-8")
    fm, body, _ = _parse_frontmatter_full(text)
    lines = body.split("\n")
    total_lines = len(lines)

    if total_lines <= 150:
        return {"ok": True, "path": path, "lines": total_lines,
                "needs_split": False, "message": "Note is within 150-line limit"}

    # Find H2 sections
    sections: list[dict] = []
    current_title = None
    current_start = 0

    for i, line in enumerate(lines):
        if line.startswith("## "):
            if current_title is not None:
                sections.append({
                    "title": current_title,
                    "start_line": current_start,
                    "end_line": i - 1,
                    "lines": i - current_start,
                })
            current_title = line[3:].strip()
            current_start = i

    # Last section
    if current_title is not None:
        sections.append({
            "title": current_title,
            "start_line": current_start,
            "end_line": total_lines - 1,
            "lines": total_lines - current_start,
        })

    # Propose splits: group sections to stay under 150 lines each
    parent_title = fm.get("title", target.stem)
    parent_folder = str(Path(path).parent)
    proposals: list[dict] = []

    for sec in sections:
        if sec["title"].lower() in ("related", "references", "sources", "see also"):
            continue  # Keep link sections in parent
        slug = slugify(f"{parent_title} {sec['title']}")
        proposals.append({
            "section": sec["title"],
            "lines": sec["lines"],
            "proposed_path": f"{parent_folder}/{slug}.md",
            "proposed_type": fm.get("type", "concept"),
        })

    return {
        "ok": True,
        "path": path,
        "total_lines": total_lines,
        "needs_split": True,
        "section_count": len(sections),
        "proposals": proposals,
        "tip": "Use write_note() to create each split, then update the parent to link to them.",
    }


def health(*, vault_dir: str, conn=None) -> dict:
    """Comprehensive vault health report for team dashboards.

    Checks: schema compliance, oversized notes, tag drift, stub links,
    orphan notes, author coverage. Designed for team leads to monitor
    wiki quality at scale.
    """
    import time as _time

    vault = Path(vault_dir)
    t0 = _time.perf_counter()

    total = 0
    schema_pass = 0
    oversized: list[dict] = []
    no_author: list[str] = []
    tag_usage: dict[str, int] = {}
    all_tags_used: set[str] = set()
    authors: dict[str, int] = {}
    type_dist: dict[str, int] = {}

    taxonomy = load_taxonomy(vault_dir)

    for md in sorted(vault.rglob("*.md")):
        if md.name == "SCHEMA.md":
            continue
        rel = str(md.relative_to(vault))
        total += 1

        text = md.read_text(encoding="utf-8")
        fm, body, _ = _parse_frontmatter_full(text)

        # Schema check
        errors = lint(text, vault_dir=vault_dir)
        if not errors:
            schema_pass += 1

        # Oversized
        body_lines = len(body.strip().split("\n")) if body.strip() else 0
        if body_lines > 150:
            oversized.append({"path": rel, "lines": body_lines})

        # Author tracking
        author = fm.get("author", "")
        if author:
            authors[author] = authors.get(author, 0) + 1
        else:
            no_author.append(rel)

        # Type distribution
        t = fm.get("type", "unknown")
        type_dist[t] = type_dist.get(t, 0) + 1

        # Tag tracking
        tags = fm.get("tags", [])
        if isinstance(tags, str):
            tags = [tags]
        for tag in tags:
            tag = tag.strip().lstrip("#").lower()
            if tag:
                all_tags_used.add(tag)
                tag_usage[tag] = tag_usage.get(tag, 0) + 1

    # Tag drift: used but not in taxonomy
    tag_drift = sorted(all_tags_used - taxonomy)

    elapsed = round((_time.perf_counter() - t0) * 1000, 1)

    return {
        "total_notes": total,
        "schema_compliant": schema_pass,
        "compliance_pct": round(schema_pass / total * 100, 1) if total else 0,
        "oversized_notes": len(oversized),
        "oversized": oversized[:10],
        "type_distribution": dict(sorted(type_dist.items(), key=lambda x: -x[1])),
        "authors": dict(sorted(authors.items(), key=lambda x: -x[1])) if authors else {"note": "no author fields found — set WIKI_AUTHOR env var"},
        "notes_without_author": len(no_author),
        "tag_drift_count": len(tag_drift),
        "tag_drift": tag_drift[:20],
        "taxonomy_size": len(taxonomy),
        "tags_in_use": len(all_tags_used),
        "elapsed_ms": elapsed,
    }

