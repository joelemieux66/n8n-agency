-- Older tenant SSO sessions may have been issued on a provider's email claim
-- outside its verified domain. Require a fresh, domain-bound sign-in.
UPDATE sessions SET revoked_at = agd_now(), revoked_reason = 'sso_policy_upgrade'
WHERE revoked_at IS NULL AND auth_method IN ('saml', 'oidc');

-- Prior mail fallbacks exposed these bearer links to requesters or application logs.
UPDATE auth_tokens SET used_at = agd_now()
WHERE used_at IS NULL AND kind IN ('verify', 'email_change', 'email_cancel', 'reset');

-- Previous API responses exposed outstanding invite links to tenant administrators.
UPDATE invites SET revoked_at = agd_now() WHERE accepted_at IS NULL AND revoked_at IS NULL;
