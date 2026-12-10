-- Rollback for 023_retire_billing_role.sql (documentation only, never auto-run).
-- No-op: the migration does not record which memberships, invites and rules carried billing.
-- The rows it leaves (member, no workspace roles) are valid for the release before it.
SELECT 1;
