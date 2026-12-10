"""Accounts, orgs and login (docs/specs/2026-10-24-login-and-auth.md).

Phase 0: schema (migration 015), auth mode resolution, CORS origins, and the
boot-time bootstrap that seeds the default org and migrates the JSON stores.
`backend.auth_gate` and `backend.roles` stay the request-side entry points.
"""
