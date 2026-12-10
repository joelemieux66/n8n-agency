-- Rollback for 009_otel.sql (documentation only, never auto-run).
DROP TABLE IF EXISTS otel_instance_map;
DROP INDEX IF EXISTS idx_otel_spans_silent;
DROP INDEX IF EXISTS idx_otel_spans_received;
DROP INDEX IF EXISTS idx_otel_spans_workflow;
DROP INDEX IF EXISTS idx_otel_spans_execution;
DROP INDEX IF EXISTS idx_otel_spans_node;
DROP INDEX IF EXISTS idx_otel_spans_instance;
DROP INDEX IF EXISTS idx_otel_spans_trace;
DROP INDEX IF EXISTS idx_otel_spans_unique;
DROP TABLE IF EXISTS otel_spans;
