-- One rollout at a time per template, and recovery of rollouts a restart interrupted.
--
-- Every write to a template copy (a rollout, Update, Save values, Save credentials) runs
-- as a rollout, and a rollback writes the same copies. Without exclusion two of them can
-- read a copy and then write it, and the last write wins (a values write could put an old
-- version back on top of a newer rollout). The partial unique index lets one rollout per
-- template be running or rolling back; a second is refused when it is inserted.
--
-- A rollout runs as a task in one process. It stamps heartbeat_at while it runs; one whose
-- heartbeat stopped (the process restarted) is marked halted by n8n_templates.service, and
-- its unfinished targets failed, so it can be rolled back.

ALTER TABLE template_rollouts ADD COLUMN IF NOT EXISTS heartbeat_at TEXT;

-- Leftovers from before this migration: keep the newest running rollout of each template,
-- halt any older one, so the unique index can be built.
UPDATE template_rollout_targets SET status = 'failed', message = 'Interrupted by a restart.', finished_at = agd_now()
 WHERE status IN ('pending', 'running')
   AND rollout_id IN (
       SELECT id FROM template_rollouts r
        WHERE r.status = 'running'
          AND r.id <> (SELECT r2.id FROM template_rollouts r2
                        WHERE r2.template_id = r.template_id AND r2.status = 'running'
                        ORDER BY r2.created_at DESC, r2.id DESC LIMIT 1));
UPDATE template_rollouts r SET status = 'halted', finished_at = agd_now()
 WHERE r.status = 'running'
   AND r.id <> (SELECT r2.id FROM template_rollouts r2
                 WHERE r2.template_id = r.template_id AND r2.status = 'running'
                 ORDER BY r2.created_at DESC, r2.id DESC LIMIT 1);

CREATE UNIQUE INDEX IF NOT EXISTS uq_template_rollouts_one_active
    ON template_rollouts (template_id) WHERE status IN ('running', 'rolling_back');
