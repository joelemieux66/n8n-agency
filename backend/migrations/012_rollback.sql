-- Rollback for 012_reliability_consumption.sql (documentation only, never auto-run).
DROP TABLE IF EXISTS consumption_buckets;
DROP TABLE IF EXISTS consumption_snapshots;
DROP TABLE IF EXISTS consumption_allowances;
DROP TABLE IF EXISTS reliability_scans;
DROP TABLE IF EXISTS reliability_dismissals;
DROP TABLE IF EXISTS reliability_findings;
DROP TABLE IF EXISTS reliability_daily_coverage;
DROP TABLE IF EXISTS reliability_daily_rollup;
