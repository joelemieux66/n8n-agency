-- Rollback for 013_alerts.sql (documentation only, never auto-run).
DROP TABLE IF EXISTS alert_notifications;
DROP TABLE IF EXISTS alert_automation_settings;
DROP TABLE IF EXISTS alert_subscriptions;
DROP TABLE IF EXISTS alert_destinations;
DROP TABLE IF EXISTS workflow_owners;
DROP TABLE IF EXISTS alerts;
