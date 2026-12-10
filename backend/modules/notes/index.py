"""Full-text index for the notes vault.

The vault itself (markdown files) is the source of truth; this index is
derived and can be rebuilt from scratch with `rebuild_index()`.

Was a separate SQLite file (data/notes.db) with an FTS5 virtual table. It now
lives in the main Postgres database and searches a tsvector, because a
file-local index does not survive more than one app replica: each would keep
its own copy and return different results for the same vault.

API contract locked by: docs/specs/second-brain-integration-2026-04-18.md §2.
Phase 2 will swap this for alternate backends (Qdrant, pgvector) — keep the
public function signatures stable and don't leak storage-specific shapes into
the return values.

Schema (backend/migrations/003_notes.sql):
  notes_fts    — title/body/tags plus a generated, weighted tsvector
  notes_meta   — per-note metadata (mtime, size, tags JSON, links JSON)
  note_links   — (src_path, target_basename) one row per wikilink occurrence;
                 target is lower-cased basename (no .md)
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from backend.database import get_db
from backend.modules.notes.parser import Note, parse_note

logger = logging.getLogger(__name__)

# Text search configuration. Must match the one in 003_notes.sql: the stored
# tsvector is built with it, so querying under a different config silently
# stops matching stemmed words.
TS_CONFIG = "english"

# Highlight markers and excerpt size, matching the old FTS5 snippet() call.
_HEADLINE_OPTS = (
    "StartSel=<mark>, StopSel=</mark>, MaxWords=14, MinWords=6, "
    "ShortWord=2, MaxFragments=1, FragmentDelimiter= … "
)


async def upsert_note(path: str, content: str, mtime: float, size: int) -> Note:
    """Parse and upsert a single note. Returns the parsed Note for callers
    that want to inspect extracted metadata (e.g., echoing tags on response).
    """
    note = parse_note(content)
    db = await get_db()

    await db.execute(
        "INSERT INTO notes_fts (path, title, body, tags) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (path) DO UPDATE SET "
        "title = EXCLUDED.title, body = EXCLUDED.body, tags = EXCLUDED.tags",
        (path, note.title, note.body, " ".join(note.tags)),
    )
    await db.execute(
        "INSERT INTO notes_meta (path, title, mtime, size, tags, links) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (path) DO UPDATE SET "
        "title = EXCLUDED.title, mtime = EXCLUDED.mtime, size = EXCLUDED.size, "
        "tags = EXCLUDED.tags, links = EXCLUDED.links",
        (
            path,
            note.title,
            mtime,
            size,
            json.dumps(note.tags),
            json.dumps(list(dict.fromkeys(note.links))),
        ),
    )
    await db.execute("DELETE FROM note_links WHERE src = ?", (path,))
    for target in set(note.links):
        await db.execute(
            "INSERT INTO note_links (src, dst) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (path, _norm_target(target)),
        )
    await db.commit()
    return note


async def remove_note(path: str) -> None:
    """Drop a note from all index tables. Idempotent."""
    db = await get_db()
    await db.execute("DELETE FROM notes_fts WHERE path = ?", (path,))
    await db.execute("DELETE FROM notes_meta WHERE path = ?", (path,))
    await db.execute("DELETE FROM note_links WHERE src = ?", (path,))
    await db.commit()


async def rename_note(old_path: str, new_path: str) -> None:
    """Move a note's index rows from old_path to new_path. Links that
    referenced old_path are NOT rewritten — callers who care about keeping
    wikilinks live should do a rewrite pass themselves."""
    db = await get_db()
    await db.execute("UPDATE notes_meta SET path = ? WHERE path = ?", (new_path, old_path))
    await db.execute("UPDATE note_links SET src = ? WHERE src = ?", (new_path, old_path))
    await db.execute("UPDATE notes_fts SET path = ? WHERE path = ?", (new_path, old_path))
    await db.commit()


async def search(query: str, tag: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    """Full-text search across title/body/tags. Returns list of {path, title,
    snippet, tags} ordered by rank. Empty query returns recent notes (by
    mtime) so the UI can present sensible defaults."""
    db = await get_db()
    params: list[Any] = []

    if query.strip():
        tsquery, args = _build_tsquery(query)
        params.extend(args)
        # The tsquery is needed three times (headline, filter, rank). A CTE
        # parses it once and keeps it to a single bound parameter.
        sql = (
            f"WITH q AS (SELECT {tsquery} AS tsq) "
            "SELECT f.path AS path, f.title AS title, "
            f"ts_headline('{TS_CONFIG}', f.body, q.tsq, '{_HEADLINE_OPTS}') AS snippet, "
            "m.tags AS tags "
            "FROM notes_fts f JOIN notes_meta m ON m.path = f.path CROSS JOIN q "
            "WHERE f.tsv @@ q.tsq "
        )
        if tag:
            sql += "AND m.tags LIKE ? "
            params.append(_tag_like(tag))
        sql += "ORDER BY ts_rank_cd(f.tsv, q.tsq) DESC, m.mtime DESC LIMIT ?"
        params.append(limit)
    else:
        sql = "SELECT path, title, '' AS snippet, tags FROM notes_meta "
        if tag:
            sql += "WHERE tags LIKE ? "
            params.append(_tag_like(tag))
        sql += "ORDER BY mtime DESC LIMIT ?"
        params.append(limit)

    rows = [dict(r) for r in await db.fetch(sql, params)]
    for r in rows:
        try:
            r["tags"] = json.loads(r["tags"])
        except Exception:
            r["tags"] = []
    return rows


async def backlinks(path: str) -> list[dict[str, Any]]:
    """All notes that wikilink to this note's basename."""
    target = _norm_target(_basename(path))
    db = await get_db()
    rows = await db.fetch(
        "SELECT l.src AS path, m.title AS title "
        "FROM note_links l LEFT JOIN notes_meta m ON m.path = l.src "
        "WHERE l.dst = ? AND l.src <> ? "
        "ORDER BY m.mtime DESC",
        (target, path),
    )
    return [dict(r) for r in rows]


async def list_tags() -> list[dict[str, Any]]:
    """All unique tags with occurrence counts, sorted by count desc."""
    db = await get_db()
    counts: dict[str, int] = {}
    for row in await db.fetch("SELECT tags FROM notes_meta"):
        try:
            for t in json.loads(row["tags"]):
                counts[t] = counts.get(t, 0) + 1
        except Exception:
            continue
    return [
        {"tag": t, "count": c}
        for t, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


async def rebuild_index(vault: Path) -> dict[str, int]:
    """Drop and re-index every .md file under vault. Skips hidden files
    (leading dot) and the archive folder.
    """
    count = 0
    db = await get_db()
    await db.execute("TRUNCATE TABLE notes_fts, notes_meta, note_links")
    await db.commit()

    for path in vault.rglob("*.md"):
        rel = path.relative_to(vault).as_posix()
        if _is_hidden(rel):
            continue
        try:
            text = path.read_text()
        except Exception as e:
            logger.warning("notes: skip %s (%s)", rel, e)
            continue
        stat = path.stat()
        await upsert_note(rel, text, stat.st_mtime, stat.st_size)
        count += 1
    return {"indexed": count}


# -- helpers ----------------------------------------------------------------


def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1].rsplit(".", 1)[0]


def _norm_target(s: str) -> str:
    return s.strip().lower()


def _is_hidden(rel: str) -> bool:
    return any(part.startswith(".") for part in rel.split("/"))


def _tag_like(tag: str) -> str:
    """LIKE pattern matching one tag inside the JSON array stored as TEXT."""
    return f"%{json.dumps(tag.lower())[1:-1]}%"


# Everything a tsquery treats as syntax. Stripped from bare terms so naive
# input can never produce a malformed query.
_TSQUERY_SYNTAX = re.compile(r"[&|!():*<>'\\\"]+")


def _build_tsquery(q: str) -> tuple[str, list[Any]]:
    """Return a `(sql_fragment, params)` pair producing a tsquery.

    Two modes, mirroring what the FTS5 version did. Input that looks like it
    carries search operators is handed to websearch_to_tsquery, which accepts
    quoted phrases, OR and leading `-` and never raises on malformed input.
    Anything else is treated as a list of prefixes, so typing `wor` still
    finds `workflow` the way FTS5's `term*` did.

    to_tsquery is strict about syntax, hence the scrubbing: an unbalanced
    quote reaching it is a 500, not a bad result.
    """
    q = q.strip()
    if any(ch in q for ch in '"()') or " OR " in q or " AND " in q:
        return f"websearch_to_tsquery('{TS_CONFIG}', ?)", [q]

    tokens = [t for t in (_TSQUERY_SYNTAX.sub("", t) for t in q.split()) if t]
    if not tokens:
        # No usable terms. Match nothing rather than erroring.
        return f"to_tsquery('{TS_CONFIG}', ?)", [""]
    return f"to_tsquery('{TS_CONFIG}', ?)", [" & ".join(f"{t}:*" for t in tokens)]
