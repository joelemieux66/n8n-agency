-- 003_rollback.sql
--
-- Drops the notes vault index. Safe in the sense that matters: the index is
-- derived from the markdown vault on disk and rebuild_index() reconstructs it
-- in full. The vault itself is untouched.

DROP INDEX IF EXISTS idx_note_links_dst;
DROP INDEX IF EXISTS idx_notes_meta_mtime;
DROP INDEX IF EXISTS idx_notes_fts_tsv;

DROP TABLE IF EXISTS note_links;
DROP TABLE IF EXISTS notes_meta;
DROP TABLE IF EXISTS notes_fts;

DELETE FROM schema_migrations WHERE version = '003';
