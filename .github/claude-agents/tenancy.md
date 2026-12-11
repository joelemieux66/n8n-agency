---
name: tenancy
paths: backend/**, modules/**
max_turns: 30
---
Hard tenancy only (docs/specs/2026-10-24-login-and-auth.md, phase 6: orgs are the tenant boundary; workspaces are a view
scope inside an org and never a security boundary). For every query, cache key, background job, websocket broadcast,
ingest token and file path the change touches, check it is limited to the caller's org: a SELECT, UPDATE or DELETE
without the org filter, an id taken from the request and used without checking it belongs to the caller's org, a
leader or scheduler loop that mixes orgs, a cache or in-memory map keyed without the org, an event pushed to every
socket, a module or MCP tool that reads across orgs, a workspace filter used as if it were access control, and an
`all` scope that means more than the caller's org. Give the request that reads or changes another org's data.
