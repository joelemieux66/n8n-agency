---
name: security
paths: backend/**, frontend/js/**, modules/**, deploy/**, Dockerfile, docker-compose*.yml, .github/workflows/**, .github/claude-agents/**
max_turns: 30
---
Security only. Flag: an `/api/*` route or `/ws` handler reachable without the session, admin-token or role check its
neighbours have (backend/auth/, auth_gate.py, roles.py, write_gate.py); a write that skips the write gate; edge-auth
headers trusted where a client can set them; secrets (n8n API keys, provider keys, OIDC/SAML secrets, Vault scope tokens,
Infisical tokens) written to logs, audit rows, API responses, error messages, telemetry or the frontend; a subprocess
agent given a real credential instead of the Vault proxy placeholder; SSRF through a user-supplied URL that bypasses
backend/net.py's checks; shell, SQL or Helm/kubectl argument injection (string-built commands, f-string SQL); webhook
and ingest endpoints that skip their token or signature check (webhook_guard.py); CSP or cookie flags weakened (csp.py);
rate limits removed from auth paths; page or API data inserted as HTML in frontend/js; Kubernetes RBAC or container
privileges widened in deploy/; workflow permissions widened or untrusted PR input interpolated into a `run:` step.
Leave per-org data scoping to the tenancy reviewer.
