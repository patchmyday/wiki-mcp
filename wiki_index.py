"""
Wiki FTS5 indexer — fast search + backlinks + tags for a markdown vault.

Schema:
  notes(path PK, title, mtime, body)        -- canonical row per .md file
  notes_fts                                  -- FTS5 over notes (porter stemming)
  links(src, dst, label)                     -- one row per [[wikilink]]
  tags(path, tag)                            -- one row per (note, tag)

Markdown is canonical (git source of truth). DB is rebuildable index.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Iterable

WIKI = Path(os.environ.get("WIKI_DIR", "/tmp/wiki")).resolve()
DB_PATH = Path(os.environ.get("WIKI_INDEX_DB", "./index.db"))
SKIP_DIRS = {".git", ".tools", ".obsidian", "node_modules", "venv", "__pycache__", ".trash"}

WIKILINK_RE = re.compile(r"\[\[([^\[\]|]+?)(?:\|([^\[\]]+))?\]\]")
TAG_RE = re.compile(r"(?:^|\s)#([a-zA-Z][\w-]{1,32})")
H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.M)


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False — required for FastAPI worker thread access.
    c = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA temp_store=MEMORY")
    c.execute("PRAGMA mmap_size=268435456")  # 256MB
    return c


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS notes (
            path  TEXT PRIMARY KEY,
            title TEXT,
            mtime REAL,
            body  TEXT
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
            title, body, content='notes', content_rowid='rowid',
            tokenize='porter unicode61 remove_diacritics 2'
        );
        CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
          INSERT INTO notes_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
        END;
        CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
          INSERT INTO notes_fts(notes_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
        END;
        CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
          INSERT INTO notes_fts(notes_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
          INSERT INTO notes_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
        END;
        CREATE TABLE IF NOT EXISTS links (
            src   TEXT NOT NULL,
            dst   TEXT NOT NULL,
            label TEXT,
            PRIMARY KEY (src, dst, label)
        );
        CREATE INDEX IF NOT EXISTS idx_links_dst ON links(dst);
        CREATE INDEX IF NOT EXISTS idx_links_src ON links(src);
        CREATE TABLE IF NOT EXISTS tags (
            path TEXT NOT NULL,
            tag  TEXT NOT NULL,
            PRIMARY KEY (path, tag)
        );
        CREATE INDEX IF NOT EXISTS idx_tags_tag ON tags(tag);
    """)
    conn.commit()


def _walk_md() -> Iterable[Path]:
    for root, dirs, files in os.walk(WIKI):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.endswith(".md"):
                yield Path(root, f)


def _build_stem_map() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for p in _walk_md():
        rel = str(p.relative_to(WIKI))
        out.setdefault(p.stem.lower(), []).append(rel)
    return out


def _resolve_link(target: str, all_stems: dict[str, list[str]]) -> str | None:
    t = target.strip()
    if t.endswith(".md"):
        cand = (WIKI / t)
        try:
            return str(cand.resolve().relative_to(WIKI))
        except Exception:
            return None
    matches = all_stems.get(t.lower(), [])
    return matches[0] if len(matches) == 1 else None


def reindex(conn: sqlite3.Connection, *, full: bool = False) -> dict:
    """Rebuild index. Incremental by default — only reads files whose mtime changed."""
    t0 = time.perf_counter()
    init_db(conn)
    cur = conn.cursor()
    existing = {row[0]: row[1] for row in cur.execute("SELECT path, mtime FROM notes").fetchall()}
    if full:
        cur.execute("DELETE FROM notes")
        cur.execute("DELETE FROM links")
        cur.execute("DELETE FROM tags")
        existing = {}

    seen: set[str] = set()
    stems = _build_stem_map()
    upserted = skipped = 0

    for p in _walk_md():
        rel = str(p.relative_to(WIKI))
        seen.add(rel)
        try:
            mtime = p.stat().st_mtime
        except FileNotFoundError:
            continue
        if existing.get(rel) and abs(existing[rel] - mtime) < 1e-3:
            skipped += 1
            continue
        try:
            text = p.read_text(errors="replace")
        except Exception:
            continue
        m = H1_RE.search(text)
        title = m.group(1).strip() if m else p.stem
        cur.execute(
            "INSERT INTO notes(path, title, mtime, body) VALUES(?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET title=excluded.title, mtime=excluded.mtime, body=excluded.body",
            (rel, title, mtime, text),
        )
        cur.execute("DELETE FROM links WHERE src=?", (rel,))
        cur.execute("DELETE FROM tags WHERE path=?", (rel,))
        for lm in WIKILINK_RE.finditer(text):
            target_raw, label = lm.group(1), lm.group(2)
            resolved = _resolve_link(target_raw, stems) or target_raw
            cur.execute("INSERT OR IGNORE INTO links(src, dst, label) VALUES(?,?,?)",
                        (rel, resolved, label))
        for tm in TAG_RE.finditer(text):
            cur.execute("INSERT OR IGNORE INTO tags(path, tag) VALUES(?,?)",
                        (rel, tm.group(1).lower()))
        upserted += 1

    deleted = 0
    for path in list(existing.keys()):
        if path not in seen:
            cur.execute("DELETE FROM notes WHERE path=?", (path,))
            cur.execute("DELETE FROM links WHERE src=?", (path,))
            cur.execute("DELETE FROM tags  WHERE path=?", (path,))
            deleted += 1

    conn.commit()
    return {"upserted": upserted, "skipped": skipped, "deleted": deleted,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1), "full": full}


def fts_search(conn: sqlite3.Connection, q: str, limit: int = 50) -> list[dict]:
    """FTS5 query. Auto-handles tag prefix, quoted phrase, multi-word AND/prefix."""
    if not q.strip():
        return []
    raw = q.strip()
    if raw.startswith("#") and " " not in raw:
        return tag_search(conn, raw[1:], limit=limit)
    if raw.startswith('"') and raw.endswith('"') and len(raw) > 2:
        match = raw  # phrase
    else:
        toks = re.findall(r"[\w]{2,}", raw)
        if not toks:
            return []
        match = " ".join(f'"{t}"*' for t in toks)
    cur = conn.cursor()
    rows = cur.execute(
        """
        SELECT n.path, n.title, snippet(notes_fts, 1, '<mark>', '</mark>', ' … ', 24) AS ctx,
               bm25(notes_fts) AS rank
          FROM notes_fts
          JOIN notes n ON n.rowid = notes_fts.rowid
         WHERE notes_fts MATCH ?
         ORDER BY rank
         LIMIT ?
        """,
        (match, limit),
    ).fetchall()
    return [{"path": r[0], "title": r[1], "ctx": r[2], "rank": r[3]} for r in rows]


def tag_search(conn: sqlite3.Connection, tag: str, limit: int = 100) -> list[dict]:
    cur = conn.cursor()
    rows = cur.execute(
        """SELECT n.path, n.title, substr(n.body,1,200) AS ctx
             FROM tags t JOIN notes n ON n.path = t.path
            WHERE t.tag = ? ORDER BY n.path LIMIT ?""",
        (tag.lower(), limit)).fetchall()
    return [{"path": r[0], "title": r[1], "ctx": r[2]} for r in rows]


def backlinks(conn: sqlite3.Connection, path: str, limit: int = 200) -> list[dict]:
    cur = conn.cursor()
    stem = Path(path).stem
    rows = cur.execute(
        """SELECT DISTINCT l.src, n.title FROM links l
           LEFT JOIN notes n ON n.path = l.src
           WHERE l.dst = ? OR l.dst = ? OR l.dst = ?
           ORDER BY l.src LIMIT ?""",
        (path, stem, stem + ".md", limit)).fetchall()
    return [{"path": r[0], "title": r[1]} for r in rows]


def list_tags(conn: sqlite3.Connection, limit: int = 200) -> list[dict]:
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT tag, COUNT(*) AS c FROM tags GROUP BY tag ORDER BY c DESC, tag LIMIT ?",
        (limit,)).fetchall()
    return [{"tag": r[0], "count": r[1]} for r in rows]


def stats(conn: sqlite3.Connection) -> dict:
    cur = conn.cursor()
    n = cur.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    nlinks = cur.execute("SELECT COUNT(*) FROM links").fetchone()[0]
    t = cur.execute("SELECT COUNT(DISTINCT tag) FROM tags").fetchone()[0]
    return {"notes": n, "links": nlinks, "tags": t,
            "db_kb": (DB_PATH.stat().st_size // 1024) if DB_PATH.exists() else 0,
            "db_path": str(DB_PATH)}


def stubs(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    """Find [[wikilinks]] that point to non-existent notes (knowledge gaps).

    A stub is a link target that doesn't match any note path or stem.
    High stub counts around a topic = knowledge gap worth filling.
    """
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT l.dst, COUNT(*) AS refs, GROUP_CONCAT(DISTINCT l.src) AS from_notes
          FROM links l
         WHERE l.dst NOT IN (SELECT path FROM notes)
           AND l.dst NOT IN (SELECT REPLACE(path, '.md', '') FROM notes)
         GROUP BY l.dst
         ORDER BY refs DESC
         LIMIT ?
    """, (limit,)).fetchall()
    return [{"target": r[0], "references": r[1],
             "from": r[2].split(",")[:5] if r[2] else []} for r in rows]


def recent(conn: sqlite3.Connection, days: int = 7, limit: int = 20) -> list[dict]:
    """Notes modified within the last N days, newest first."""
    import time as _time
    cutoff = _time.time() - (days * 86400)
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT path, title, mtime, LENGTH(body) AS size
          FROM notes
         WHERE mtime >= ?
         ORDER BY mtime DESC
         LIMIT ?
    """, (cutoff, limit)).fetchall()
    from datetime import datetime
    return [{"path": r[0], "title": r[1],
             "modified": datetime.fromtimestamp(r[2]).strftime("%Y-%m-%d %H:%M"),
             "size": r[3]} for r in rows]


def orphans(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """Notes with zero incoming links — potential orphans needing integration."""
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT n.path, n.title
          FROM notes n
         WHERE n.path NOT IN (
             SELECT DISTINCT l.dst FROM links l
             UNION
             SELECT DISTINCT l.dst || '.md' FROM links l
         )
         ORDER BY n.path
         LIMIT ?
    """, (limit,)).fetchall()
    return [{"path": r[0], "title": r[1]} for r in rows]


if __name__ == "__main__":
    import json
    import sys
    conn = _connect()
    if "--full" in sys.argv:
        print(json.dumps(reindex(conn, full=True), indent=2))
    elif "--stats" in sys.argv:
        print(json.dumps(stats(conn), indent=2))
    elif "--search" in sys.argv:
        q = sys.argv[sys.argv.index("--search") + 1]
        for r in fts_search(conn, q, limit=10):
            print(f"  {r['rank']:>7.2f}  {r['path']}")
            print(f"          {r['ctx'][:140]}")
    else:
        print(json.dumps(reindex(conn), indent=2))
