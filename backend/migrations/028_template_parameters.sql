-- Per-customer template parameters.
--
-- A template declares named node fields that each deployed copy sets for itself
-- (n8n_templates/params.py). The copy's values are written into the definition
-- before it is deployed, so they are never reported as local changes.

-- [{key, label, description, node, path, kind, required}]
ALTER TABLE workflow_templates ADD COLUMN IF NOT EXISTS parameters TEXT NOT NULL DEFAULT '[]';

-- {key: value} as deployed on this copy; a missing key uses the template's value.
ALTER TABLE template_links ADD COLUMN IF NOT EXISTS params TEXT NOT NULL DEFAULT '{}';
