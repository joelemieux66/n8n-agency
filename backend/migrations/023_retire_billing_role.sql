-- The billing org role is gone. Rows that still carry it move to member with no workspace roles.

UPDATE memberships SET org_role = 'member', workspace_roles_json = '{}' WHERE org_role = 'billing';

-- Open invites for the role are revoked.
UPDATE invites SET revoked_at = agd_now()
WHERE org_role = 'billing' AND accepted_at IS NULL AND revoked_at IS NULL;

-- IdP group rules that map to billing become member with no workspace roles. Rule order is kept.
UPDATE idps
SET group_role_map_json = (
        SELECT jsonb_agg(
                   CASE WHEN r.rule ->> 'org_role' = 'billing'
                        THEN r.rule || '{"org_role": "member", "workspace_roles": {}}'::jsonb
                        ELSE r.rule END
                   ORDER BY r.ord)::text
        FROM jsonb_array_elements(idps.group_role_map_json::jsonb) WITH ORDINALITY AS r(rule, ord)
    ),
    updated_at = agd_now()
WHERE group_role_map_json LIKE '%"billing"%';
