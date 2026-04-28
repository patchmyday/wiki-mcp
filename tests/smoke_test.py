"""Smoke test for wiki-mcp.

Spawns the server as a subprocess, talks to it via MCP stdio, exercises
key tools, and asserts the responses are sane. CI gate.

Exits non-zero on any failure.
"""
from __future__ import annotations
import asyncio
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VAULT = REPO / "tests" / "fixture-vault"
DB = REPO / "tests" / "_smoke.db"

# Ensure clean DB between runs
if DB.exists():
    DB.unlink()

sys.path.insert(0, str(REPO))


def fail(msg: str) -> None:
    print(f"❌ FAIL: {msg}")
    sys.exit(1)


def ok(msg: str) -> None:
    print(f"✓ {msg}")


async def main() -> None:
    from mcp.client.stdio import stdio_client, StdioServerParameters
    from mcp import ClientSession

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO / "server.py")],
        env={
            "WIKI_DIR": str(VAULT),
            "WIKI_INDEX_DB": str(DB),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        },
    )

    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            # 1. tool catalog
            tools = await s.list_tools()
            names = sorted(t.name for t in tools.tools)
            expected = sorted([
                "search", "get_note", "backlinks", "list_tags",
                "taxonomy", "stats", "lint_note", "frontmatter_template",
                "write_note", "update_note", "append_section", "reindex",
            ])
            if names != expected:
                fail(f"tool catalog mismatch.\n  got: {names}\n  want: {expected}")
            ok(f"12 tools registered: {names}")

            # 2. stats — index built at boot
            res = await s.call_tool("stats", {})
            d = json.loads(res.content[0].text)
            if d.get("notes", 0) < 3:
                fail(f"expected ≥3 notes, got {d.get('notes')}")
            ok(f"index built: {d['notes']} notes, {d['links']} links, {d['tags']} tags")

            # 3. taxonomy auto-loaded from fixture SCHEMA.md
            res = await s.call_tool("taxonomy", {})
            d = json.loads(res.content[0].text)
            if "waf" not in d["tags"] or "vulnerability" not in d["tags"]:
                fail(f"taxonomy missing expected tags: {d['tags']}")
            if "runbook" not in d["valid_types"]:
                fail(f"valid_types missing 'runbook': {d['valid_types']}")
            ok(f"taxonomy loaded: {d['tag_count']} tags, {len(d['valid_types'])} types")

            # 4. search returns the Jenkins note
            res = await s.call_tool("search", {"query": "args4j", "limit": 5})
            d = json.loads(res.content[0].text)
            if d["count"] == 0:
                fail("search('args4j') returned 0 hits")
            paths = [h["path"] for h in d["hits"]]
            if not any("jenkins" in p.lower() for p in paths):
                fail(f"search did not find jenkins note. hits: {paths}")
            ok(f"search('args4j') → {d['count']} hits, top: {paths[0]}")

            # 5. backlinks: openobserve.md should link from f5-waf
            res = await s.call_tool("backlinks", {"path": "entities/openobserve.md"})
            d = json.loads(res.content[0].text)
            if d["count"] < 1:
                fail(f"expected ≥1 backlink to openobserve, got {d['count']}")
            ok(f"backlinks(openobserve) → {d['count']} sources")

            # 6. frontmatter_template
            res = await s.call_tool("frontmatter_template", {"type": "runbook"})
            d = json.loads(res.content[0].text)
            if not d.get("ok"):
                fail(f"frontmatter_template failed: {d}")
            if "## Steps" not in d["skeleton_body"]:
                fail("runbook skeleton missing 'Steps' section")
            ok("frontmatter_template(runbook) returned valid skeleton")

            # 7. lint_note rejects bad body
            res = await s.call_tool("lint_note", {"body": "no frontmatter, no wikilinks"})
            d = json.loads(res.content[0].text)
            if d["ok"]:
                fail("lint_note should reject empty body")
            ok(f"lint_note caught {len(d['errors'])} schema violations")

            # 8. write_note → search finds it → cleanup
            test_title = "CI Smoke Test Note"
            res = await s.call_tool("write_note", {
                "folder": "Bug-Bounty",
                "title": test_title,
                "body": "Smoke test body. References [[F5 BIG-IP WAF]] for link rule.",
                "type": "runbook",
                "tags": ["runbook", "vulnerability"],
            })
            d = json.loads(res.content[0].text)
            if not d.get("ok"):
                fail(f"write_note failed: {d}")
            written_path = d["path"]
            ok(f"write_note created {written_path}")

            res = await s.call_tool("search", {"query": "smoke test", "limit": 3})
            d = json.loads(res.content[0].text)
            if not any(test_title in (h.get("title") or "") for h in d["hits"]):
                fail("newly written note not findable via search (auto-reindex broken)")
            ok("auto-reindex confirmed: new note searchable immediately")

            # cleanup file
            written_full = VAULT / written_path
            if written_full.exists():
                written_full.unlink()

            # 9. tag-not-in-taxonomy is rejected
            res = await s.call_tool("write_note", {
                "folder": "Bug-Bounty",
                "title": "Bad Tag Test",
                "body": "[[link]]",
                "type": "concept",
                "tags": ["nonexistent-fake-tag-xyz"],
            })
            d = json.loads(res.content[0].text)
            if d.get("ok"):
                fail("write_note should reject unknown tag")
            if "taxonomy" not in d.get("error", ""):
                fail(f"unexpected error: {d}")
            ok("taxonomy enforcement rejected unknown tag")

            # 10. duplicate title rejected
            res = await s.call_tool("write_note", {
                "folder": "entities",
                "title": "F5 BIG-IP WAF",   # already exists
                "body": "[[OpenObserve]]",
                "type": "entity",
                "tags": ["waf"],
            })
            d = json.loads(res.content[0].text)
            if d.get("ok"):
                fail("write_note should reject duplicate title-slug")
            ok("dedupe rejected duplicate")

    # cleanup DB
    if DB.exists():
        DB.unlink()
    print("\n🎉 ALL SMOKE TESTS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
