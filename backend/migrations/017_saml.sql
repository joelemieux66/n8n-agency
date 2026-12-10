-- Login spec phase 3: SAML. The IdP's NameID and SessionIndex on a session, for single logout.

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS idp_name_id TEXT;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS idp_session_index TEXT;
CREATE INDEX IF NOT EXISTS idx_sessions_idp_name_id ON sessions(idp_id, idp_name_id) WHERE idp_name_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_saml_assertion_ids_seen ON saml_assertion_ids(seen_at);
