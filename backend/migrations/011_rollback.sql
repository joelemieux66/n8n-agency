-- Rollback for 011_ticket_sink.sql (documentation only, never auto-run).
DROP INDEX IF EXISTS idx_ticket_sink_updated;
DROP TABLE IF EXISTS ticket_sink_state;
