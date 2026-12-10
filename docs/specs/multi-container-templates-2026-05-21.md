# Multi-container templates (bundles)

Status: spec. Ready for `agd-builder` to implement.
Owner: `agd-architect`. Date: 2026-05-21. Ledger task #23.

## Problem

`docker_mgr` templates today are 1-container shaped. `Template.build(fields)` returns `(container_config, volume_names)`, and `deployer.deploy()` pulls one image, creates volumes, starts one container, emits one `done` event. This blocks every stack-shaped template we want next: Infisical (app + postgres + redis), MongoDB + mongo-express, Postgres + pgAdmin, n8n queue mode, ELK, etc. Infisical is the forcing function. The local test rig (`docker-compose.test.yml`) already proves the triplet works; we want the same triplet behind a Containers tile.

This is also the foundation for the first-run "stand up your stack" wizard (task #22): the wizard composes a bundle from selected pieces and deploys it as a unit.

## Goals and non-goals

Goals:
- One template can describe N containers with `depends_on`, deploy them in topo order, and present as one tile + one deploy flow.
- Shared field values (one DB password used by 3 containers) entered once.
- Backward compatible: the 8 existing single-container templates keep working with zero edits.
- Bundle-aware destroy and recreate so users do not have to chase three containers separately.
- Community JSON loader extended to express bundles. Single-container JSON keeps working.

Non-goals:
- Cross-host orchestration. Bundles are single Docker host only.
- Health-gated startup (waiting for postgres ready). Out of scope for v1; documented as future work behind compose-style `condition: service_healthy`.
- Networking primitives. We rely on the default bridge plus existing compose-service hostname resolution. No custom user-defined networks in v1.
- A new compose translator. We continue to call the Docker Engine API per container.

## Decision summary

| # | Question | Decision |
|---|---|---|
| 1 | `Template.build` return type | Discriminator: builder returns `BuildResult = ContainerSpec | tuple[dict, list[str]] | list[ContainerSpec]`. Adapter at deploy time normalises to `list[ContainerSpec]`. |
| 2 | Deploy order | Topological sort over `depends_on`. Cycle rejected at template-registration time. |
| 3 | Shared fields | Single shared `fields_dict`. Builder threads values across specs. `template_state` mints any auto-generated shared secrets (e.g. `db_password`) keyed by `bundle_id`, not per-container. |
| 4 | SSE protocol | New `bundle_step` event `{current, total, container_name}` framing each per-container phase. Existing `step` events untouched. One `done` event per bundle with `containers: [{name, id, url, role}]`. |
| 5 | Mid-bundle error | No auto-rollback. Already-started containers stay up. `error` event carries `{partial: true, started: [...], remaining: [...]}` so UI can show "retry the rest" or "tear down what was started" choice. |
| 6 | Destroy | Bundle-aware: members carry `ageniusdesk.bundle=<template_id>:<instance_name>` label. Default destroy is single-container; modal detects siblings and offers "destroy whole bundle". |
| 7 | UI grouping | Bundles fake a `compose_project` name of `agd-bundle-<template_id>-<instance_name>`. No new tier in `containers.js`. |
| 8 | Recreate | "Recreate" on a bundle member recreates that member. New "Recreate bundle" action recreates all members in topo order. |
| 9 | Migration | None. No bundles deployed today. Invariant: a Template either always returns single-container shape or always bundle shape. Switching shape between releases breaks recreate. |
| 10 | Community JSON | `containers: [...]` array (presence flips to bundle mode). Singular `container_config` remains valid for legacy templates. |

## ContainerSpec interface

```python
@dataclass
class ContainerSpec:
    name: str                  # short, becomes "agd-<bundle>-<name>" container name
    config: dict               # aiodocker create-payload (Image, Env, HostConfig, Labels)
    volumes: list[str]         # named volumes to ensure-create before container
    depends_on: list[str] = [] # names of sibling ContainerSpecs that must start first
    role: str = "service"      # "primary" | "service". UI uses "primary" for Open URL and port discovery.
    healthcheck: dict | None = None   # reserved, ignored in v1
    expose_port: int | None = None    # the host port to use for the bundle's primary URL
```

Exactly one spec in a bundle should be `role="primary"`. If zero, the deployer picks the spec with the lowest topo index. If more than one, registration fails.

## Topological sort: Infisical worked example

```
infisical-db        (depends_on: [])
infisical-redis     (depends_on: [])
infisical           (depends_on: [infisical-db, infisical-redis], role=primary, expose_port=8080)
```

Valid orderings: `[db, redis, infisical]` or `[redis, db, infisical]`. Deployer picks lexicographic on ties for determinism. Cycle detection uses Kahn's algorithm; on cycle, `registration_error` is raised at module import time (built-in) or at JSON load time (community), so the template never reaches the UI.

## Shared field threading

The bundle builder gets the same `fields: dict` the user submitted. It owns:
- Reading user-entered fields once.
- Generating auto-minted secrets via `_rand_key()` when the user did not supply them.
- Persisting those secrets to `template_state.load("bundle:<template_id>", instance_name)` so redeploys keep the same `DB_PASSWORD`, `ENCRYPTION_KEY`, etc. The Infisical/postgres pair must agree on a password across redeploys for the same reason n8n must keep `N8N_ENCRYPTION_KEY` stable.
- Threading values into each `ContainerSpec.config["Env"]`.

Storage key for bundles: `template_state.load("bundle:<template_id>", instance_name)`. The `bundle:` prefix avoids collision with the existing `n8n`, `postgres`, etc. namespaces.

## SSE protocol

Event stream for a 3-container bundle deploy. ASCII flow:

```
client                deployer
  |  POST /deploy        |
  | -------------------> |
  |  {deploy_id}         |
  | <------------------- |
  |  SSE /progress       |
  | -------------------> |
  |                      |  bundle_step  {current:1, total:3, container_name:"infisical-db"}
  |                      |  step         {message:"Pulling postgres:14-alpine..."}
  |                      |  step         {message:"Volume agd-bundle-infisical-db-prod created."}
  |                      |  step         {message:"Container agd-infisical-db-prod created."}
  |                      |  step         {message:"Started."}
  |                      |  bundle_step  {current:2, total:3, container_name:"infisical-redis"}
  |                      |  step         ...
  |                      |  bundle_step  {current:3, total:3, container_name:"infisical"}
  |                      |  step         ...
  |                      |  done         {containers:[{name,id,url,role}, ...], primary_url:"http://host:8080"}
  |                      |  null         (sentinel)
```

Single-container deploys keep emitting the same events they do today. The `bundle_step` event is the discriminator the frontend uses to switch into bundle-deploy framing ("Container 2 of 3").

`done` event payload for bundles:
```json
{
  "event": "done",
  "bundle": true,
  "template_id": "infisical",
  "bundle_id": "infisical:prod",
  "primary_url": "http://host:8080",
  "containers": [
    {"name": "agd-infisical-db-prod", "id": "abc...", "url": "", "role": "service"},
    {"name": "agd-infisical-redis-prod", "id": "def...", "url": "", "role": "service"},
    {"name": "agd-infisical-prod", "id": "ghi...", "url": "http://host:8080", "role": "primary"}
  ]
}
```

For single-container deploys, the existing flat `{container_id, container_name, url, template_id}` shape is preserved. The frontend branches on `bundle === true`.

## Mid-bundle error handling

Decision: do not auto-rollback. Container 2 fails to start; containers 1 stays running. Reasoning:
- Auto-teardown is destructive. If the operator wants to inspect logs on container 1 to diagnose why container 2 failed, we just deleted their evidence.
- Many failure modes are transient (port collision, image pull rate limit). User can fix and retry the remaining containers.
- Cleanup is one button click via bundle-destroy.

`error` event payload on mid-bundle failure:
```json
{
  "event": "error",
  "message": "infisical-redis: container start failed: port 6379 already in use",
  "partial": true,
  "bundle_id": "infisical:prod",
  "started": ["agd-infisical-db-prod"],
  "failed": "infisical-redis",
  "remaining": ["infisical"]
}
```

UI shows two buttons:
1. "Destroy partial bundle" — calls `DELETE /api/containers/bundle/<bundle_id>?remove_volumes=true`.
2. "Retry from <failed>" — calls `POST /api/containers/deploy/resume` with `{bundle_id, from_container, fields}`. Phase 2 feature; for v1, just surface the partial state and let the user destroy and redeploy.

## Destroy semantics

Label minted on every bundle member:
```
ageniusdesk.bundle = <template_id>:<instance_name>
ageniusdesk.bundle.role = primary | service
ageniusdesk.bundle.member = <spec.name>
```

API additions:
- `DELETE /api/containers/bundle/<bundle_id>?remove_volumes=<bool>` — destroys every container with matching `ageniusdesk.bundle` label. Returns `{ok, removed: [...names], volumes_removed: [...], instances_removed: [...]}`.
- `GET /api/containers/bundle/<bundle_id>` — returns the member list for cascade UIs.

Single-container `DELETE /api/containers/<id>` keeps working unchanged. The frontend modal inspects `labels["ageniusdesk.bundle"]` on the row being destroyed; if present, it adds a second checkbox: "Destroy entire bundle (3 containers)". Default unchecked. Single-container destroy of a bundle member is allowed (so users can hand-edit), but is flagged as "Advanced".

## UI grouping

Bundles fake a `compose_project` value. Specifically, every bundle container gets `Labels["com.docker.compose.project"] = f"agd-bundle-{template_id}-{instance_name}"`. Two reasons:

1. `containers.js:renderGrouped()` already groups by `compose_project`. Bundles get clean visual grouping with zero new code.
2. The "filter by project" pill bar in `renderFilterBar()` picks them up automatically.

Why not a new third tier ("AgeniusDesk bundles" > "Compose" > "Standalone"): adds nesting depth, breaks the flat project filter, and reuses a well-trodden Docker convention. Power users who run `docker compose ls` will see our bundles listed alongside their own compose projects. That is correct and intentional.

The compose-project label is purely a UI convenience; the `ageniusdesk.bundle` label remains the source of truth for bundle membership (destroy, recreate, inspect).

## Recreate semantics

Two paths:

| Action | Scope | UI surface |
|---|---|---|
| Recreate (single) | One container | Existing `Recreate (pull latest)` in row dropdown |
| Recreate bundle | All members, topo order | New `Recreate bundle` in row dropdown when row has `ageniusdesk.bundle` label |

Bundle recreate goes through `deployer.recreate_bundle(bundle_id)`. It re-derives specs from the persisted bundle definition (`template_state.load("bundle:<template_id>", instance_name)` carries `{template_id, instance_name, fields}` so we can call `template.build(fields)` again), pulls images, then for each spec in topo order: stop + delete + create + start. Emits the same SSE shape as `deploy_bundle`.

The persisted bundle definition is the bundle's source of truth for replay. It is written at the end of a successful initial deploy, not at the start, so failed deploys do not poison future recreates.

## Migration plan

No data migration. Invariant for future-you:

> Once a `Template` has been deployed at least once as bundle-shaped, never change its `build()` to return single-container shape (or vice versa). The persisted bundle definition assumes shape stability. If you must change shape, bump the template `id` (e.g. `infisical` -> `infisical-v2`) and treat it as a different template.

For community JSON templates, the loader rejects loading the same `id` from two files. We add a one-shot check at load time: if `data/template_state/bundle:<id>/*.json` exists but the loaded template is single-shaped, log a warning and skip the template. Keeps a stale community JSON edit from breaking running bundles.

## Community JSON schema

The loader at `templates._build_community` is extended. The shape is detected by the presence of a top-level `containers` array.

Single-container (existing, unchanged):
```json
{
  "id": "example",
  "name": "Example",
  "image": "example/example:latest",
  "fields": [...],
  "container_config": {...},
  "volumes": ["agd-example-{instance_name}"]
}
```

Bundle (new):
```json
{
  "id": "infisical",
  "name": "Infisical",
  "category": "secrets",
  "icon": "🔐",
  "description": "Self-hosted secret server with Postgres + Redis.",
  "fields": [
    {"id": "instance_name", "label": "Instance name", "type": "text", "default": "prod"},
    {"id": "port", "label": "Host port", "type": "number", "default": 8080},
    {"id": "db_password", "label": "DB password (auto if blank)", "type": "password", "required": false}
  ],
  "containers": [
    {
      "name": "infisical-db",
      "image": "postgres:14-alpine",
      "config": {
        "Image": "postgres:14-alpine",
        "Env": [
          "POSTGRES_USER=infisical",
          "POSTGRES_PASSWORD={db_password}",
          "POSTGRES_DB=infisical"
        ],
        "HostConfig": {"Binds": ["{volume:db}:/var/lib/postgresql/data"]}
      },
      "volumes": {"db": "agd-bundle-infisical-{instance_name}-db"},
      "role": "service"
    },
    {
      "name": "infisical-redis",
      "image": "redis:7-alpine",
      "config": {
        "Image": "redis:7-alpine",
        "HostConfig": {"Binds": ["{volume:redis}:/data"]}
      },
      "volumes": {"redis": "agd-bundle-infisical-{instance_name}-redis"},
      "role": "service"
    },
    {
      "name": "infisical",
      "image": "infisical/infisical:latest-postgres",
      "depends_on": ["infisical-db", "infisical-redis"],
      "role": "primary",
      "expose_port": "{port}",
      "config": {
        "Image": "infisical/infisical:latest-postgres",
        "Env": [
          "ENCRYPTION_KEY={encryption_key}",
          "AUTH_SECRET={auth_secret}",
          "DB_CONNECTION_URI=postgres://infisical:{db_password}@{bundle_host:infisical-db}:5432/infisical?sslmode=disable",
          "REDIS_URL=redis://{bundle_host:infisical-redis}:6379",
          "SITE_URL=http://localhost:{port}",
          "TELEMETRY_ENABLED=false",
          "HTTPS_ENABLED=false"
        ],
        "HostConfig": {"PortBindings": {"8080/tcp": [{"HostPort": "{port}"}]}}
      }
    }
  ],
  "auto_secrets": ["db_password", "encryption_key", "auth_secret"]
}
```

Template substitution additions:
- `{volume:<key>}` resolves to the named volume defined in the spec's `volumes` map.
- `{bundle_host:<sibling_name>}` resolves to the sibling container's resolvable hostname (we use the container name on the default bridge with the bundle's user-defined network attached; see Networking below).
- `{port}`, `{instance_name}`, and any field id resolve as today.
- Fields listed in `auto_secrets` are minted by the bundle builder if not supplied, and persisted via `template_state` for redeploy stability.

## Networking

For sibling-to-sibling resolution by name, the deployer creates one user-defined bridge network per bundle: `agd-bundle-<template_id>-<instance_name>-net`. All members of the bundle are attached to this network at create time. Container names on a user-defined bridge are DNS-resolvable from siblings. The default bridge does not provide DNS, so we must opt in.

This is the one networking primitive we add. It is local to the bundle. Members are still also reachable from the host on their published ports.

## Verification / test plan

Concrete checklist for the builder agent:

1. Unit: `bundle.topological_sort()` on the Infisical example produces a valid order; on a cycle, raises `BundleCycleError`.
2. Unit: `Template.build()` returning legacy 2-tuple is normalised to a 1-element `list[ContainerSpec]` by `bundle.normalise_build_result()`.
3. Unit: shared `auto_secret` is generated once, threaded into multiple specs' Env, persisted to `template_state`, and reused on a second `build()` call.
4. Integration: register an Infisical community JSON at `/app/data/templates/infisical.json`. Click the tile. Fill `instance_name=test1`, leave passwords blank. Expect:
   - 3 containers running, all labelled `ageniusdesk.bundle=infisical:test1`.
   - Bundle network `agd-bundle-infisical-test1-net` exists, all 3 attached.
   - `http://<public_host>:8080` reaches the Infisical UI.
   - Functional parity with `docker compose -f docker-compose.test.yml up infisical infisical-db infisical-redis`.
5. Integration: destroy one member. Modal offers "Destroy entire bundle". Choose yes with `remove_volumes=true`. Expect all 3 containers, 2 volumes, and the bundle network removed.
6. Integration: deploy Infisical again with the same `instance_name=test1`. Expect the same auto-minted passwords (from `template_state`) so re-deploying does not lock you out of the previous DB.
7. Regression: deploy plain `n8n` (single-container). Expect existing single-container SSE protocol, no `bundle_step` events, `done` payload in legacy shape.
8. Regression: deploy plain `postgres`, `redis`, `mongodb` and any community JSON template that exists today. Zero behaviour change.
9. Failure: deploy Infisical with `port=8080` while something else holds 8080. Expect `error` event with `partial: true`, `started=["infisical-db", "infisical-redis"]`, `failed="infisical"`. UI shows partial-bundle banner.
10. Recreate: trigger "Recreate bundle" on a deployed Infisical. Expect all 3 containers pulled fresh and restarted in topo order. Data volume survives.

## Open questions

1. **Bundle field UX** — Infisical needs 3 auto-secrets the user never sees. Do we collapse the form to just `instance_name + port` and put a "Show advanced" link for the 3 password fields, or always show them with auto-mint hints? Recommend: collapse by default with an advanced section. Confirm with the maintainer.
2. **Sandbox deploy of Infisical inside the LXC sandbox** — does the LXC have enough headroom to host a 3-container bundle plus n8n plus the dashboard plus whatever the contact deploys? Worth profiling before we ship the Infisical bundle as a featured tile.
3. **Health gating** — postgres takes a few seconds to be ready. Infisical retries DB connection on boot, so this is fine in practice. But MongoDB + mongo-express is brittle without it. Defer or implement `healthcheck` + `condition: service_healthy` in v1?
4. **Bundle update channel** — when the Infisical JSON template ships an updated `image:` tag, do existing instances get a notification ("Update available")? Out of scope for this spec but worth flagging.

## File punch-list for builder

| File | Change |
|---|---|
| `backend/modules/docker_mgr/bundle.py` | New module. Spec scaffold landed today; builder fills in `topological_sort`, `normalise_build_result`, `mint_bundle_id`, `bundle_labels`. |
| `backend/modules/docker_mgr/templates.py` | Add `bundle_id: str | None = None` to `Template`. Extend `_build_community` to recognise `containers: [...]`. Validate cycles + primary count at registration. |
| `backend/modules/docker_mgr/deployer.py` | New `deploy_bundle(deploy_id, template, fields, public_host)`. Existing `deploy()` becomes a thin wrapper that calls `deploy_bundle` for bundle templates and the existing path for single-container. Add `recreate_bundle(bundle_id)`. |
| `backend/modules/docker_mgr/router.py` | New `DELETE /api/containers/bundle/<bundle_id>`, `GET /api/containers/bundle/<bundle_id>`, `POST /api/containers/bundle/<bundle_id>/recreate`. |
| `backend/modules/docker_mgr/template_state.py` | No code change. Document the `bundle:<template_id>` namespace convention in the module docstring. |
| `frontend/js/views/containers.js` | Handle `bundle_step` SSE event (progress framing). Branch `done` event on `bundle === true`. Detect `ageniusdesk.bundle` label on rows: surface "Recreate bundle" + "Destroy bundle" affordances. |
| `data/templates/infisical.json` | New community template (the integration test target). Author this last, after the runtime works. |
| `tests/docker_mgr/test_bundle.py` | New. Cover topological sort, shape normalisation, cycle rejection, shared-secret threading. |
| `docs/community-template-schema.md` | Extend with the `containers` array shape. |
