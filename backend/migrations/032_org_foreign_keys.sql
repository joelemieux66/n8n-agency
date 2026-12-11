-- 032: org_id on workspaces, ingest_tokens (019), instance_groups, workflow_templates and template_rollouts (027)
-- references orgs(id), like the 015 tables. NOT VALID: new and updated rows are checked, existing rows are not,
-- so an install with a stray org id still boots. VALIDATE CONSTRAINT by hand once those rows are fixed.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'workspaces_org_id_fkey') THEN
        ALTER TABLE workspaces ADD CONSTRAINT workspaces_org_id_fkey FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID;
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ingest_tokens_org_id_fkey') THEN
        ALTER TABLE ingest_tokens ADD CONSTRAINT ingest_tokens_org_id_fkey FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID;
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'instance_groups_org_id_fkey') THEN
        ALTER TABLE instance_groups ADD CONSTRAINT instance_groups_org_id_fkey FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID;
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'workflow_templates_org_id_fkey') THEN
        ALTER TABLE workflow_templates ADD CONSTRAINT workflow_templates_org_id_fkey FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID;
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'template_rollouts_org_id_fkey') THEN
        ALTER TABLE template_rollouts ADD CONSTRAINT template_rollouts_org_id_fkey FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID;
    END IF;
END $$;
