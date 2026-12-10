-- Notes vault index.
--
-- Previously a separate SQLite file (data/notes.db) using an FTS5 virtual
-- table. That does not survive more than one app replica: each one would keep
-- its own local index and return different search results for the same vault.
-- The index moves into the main database and full-text search moves to
-- tsvector.
--
-- The vault (markdown on disk) stays the source of truth; everything here is
-- derived and can be rebuilt with rebuild_index().

CREATE TABLE IF NOT EXISTS notes_fts (
    path  TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    body  TEXT NOT NULL DEFAULT '',
    tags  TEXT NOT NULL DEFAULT '',
    -- Weighted so a title hit outranks a body hit, which is what bm25 over
    -- the old FTS5 column set did in practice. Generated rather than trigger
    -- maintained: to_tsvector with an explicit config is immutable, so the
    -- column cannot drift out of sync with the text it indexes.
    tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(tags, '')), 'B') ||
        setweight(to_tsvector('english', coalesce(body, '')), 'C')
    ) STORED
);

CREATE INDEX IF NOT EXISTS idx_notes_fts_tsv ON notes_fts USING GIN (tsv);

CREATE TABLE IF NOT EXISTS notes_meta (
    path  TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    mtime DOUBLE PRECISION NOT NULL DEFAULT 0,
    size  BIGINT NOT NULL DEFAULT 0,
    -- JSON arrays kept as TEXT: callers json.loads these and the API echoes
    -- them back as lists.
    tags  TEXT NOT NULL DEFAULT '[]',
    links TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_notes_meta_mtime ON notes_meta(mtime DESC);

CREATE TABLE IF NOT EXISTS note_links (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    PRIMARY KEY (src, dst)
);

CREATE INDEX IF NOT EXISTS idx_note_links_dst ON note_links(dst);
