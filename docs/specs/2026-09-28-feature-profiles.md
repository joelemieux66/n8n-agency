# Feature profiles and switches

Status: IMPLEMENTED phase 1 (2026-09-28). Origin: the agency-product call with Miha Ambroz and Andrea Della Corte on 2026-09-25. Miha's point: the app is broad, and broad tools get rejected at first contact because every menu is visible. Agencies, hosting partners, enterprise platform teams and solo builders each need a different subset. Let each installation switch features on and off, and learn from the choices which profile needs what.

## What it does

An installation has a **profile** (a default set of features) and per-feature **overrides**. The resolved set decides three things:

1. **Sidebar and views.** A switched-off feature's nav entries disappear and its views are unreachable, including by deep link. Settings tabs and Overview widgets that belong to it are hidden too.
2. **API.** Requests under the feature's API prefixes answer `404 {"detail": "feature_disabled", "feature": "<id>"}`. Ingest paths stay open (`/api/llm-cost/ingest`, the OTel receiver, n8n event ingest) so data keeps landing while the surface is off.
3. **Background work.** The reliability scan, the consumption refresh, alert delivery and the LLM Cost poller check their switch on every tick and stand down when it is off. No restart needed either way.

Core features (Overview, Workflows, Executions/Errors, Instances, Secrets, Admin and settings) cannot be switched off.

## Catalog

| Id | Group | Surfaces |
|---|---|---|
| overview, workflows, errors, instances, secrets, admin | core | always on |
| promote | operate | Promote view, `/api/promote` |
| observe | operate | Observe view, `/api/otel/*` except the receiver at `/api/otel/v1/*`, which stays open |
| reliability | operate | Reliability view, `/api/reliability`, hourly scan |
| alerts | operate | Settings › Alerts and Error Handler, workflow alerts panel, `/api/alerts`, delivery loop |
| activity | operate | Activity view |
| insights | operate | Insights view, `/api/insights` |
| consumption | operate | consumption panel, `/api/insights/consumption`, refresh loop; requires insights |
| llm_cost | operate | LLM Cost view, `/api/llm-cost` (ingest stays open), poller |
| containers | operate | Containers view, Settings › Targets, `/api/containers`, `/api/k8s` |
| agents | build | Agents view, LangGraph widget, `/api/langgraph` |
| codelab | build | Code Lab view |
| harness | build | Harness views, `/api/notes` |
| assistant | build | Models, MCP Servers, chat, Assistant widget |
| backup | admin | Import and Export views |
| analytics | admin | Analytics view |

Profiles: **Agency** (operate set without containers and the event stream), **MSP / hosting partner** (agency plus containers and Activity), **Enterprise platform team** (everything), **Builder** (core plus Code Lab, Agents, Harness, Assistant, backup), **Everything** (default when no profile is chosen, so existing installations see no change).

## Where it lives

- `backend/features.py`: catalog, profiles, resolution (`profile → overrides → dependencies → core`), the path gate, state in `config.json["features"] = {profile, overrides}` behind an mtime cache.
- `backend/modules/features/`: `GET /api/features` (viewer), `PUT /api/features` and `PUT /api/features/{id}` (admin, audited).
- `backend/main.py`: the `feature_gate` middleware; `/api/status` carries `features` (enabled ids and the view, settings-tab and widget maps) so the frontend applies it on boot.
- Frontend: `applyFeatures` in `app.js` hides nav entries and removes views; `settings.js` hides tabs; `dashboard.js` filters widgets; `insights.js` and `workflows.js` gate their panels. Settings › Features (`settings-features.js`) is the admin surface: profile cards plus grouped switches with override pills and a reset per feature.
- The old `feature_overrides` (license tiers) is untouched and still read by `license.has_feature`; it is a separate, dormant mechanism.

## Not in phase 1

- **First-run profile pick.** The setup wizard should ask "who is this for?" and set the profile. Until then a fresh install is on Everything, and the Features tab is where the choice happens.
- **Per-user hiding.** Toggles are per installation. A per-user "hide from my sidebar" already exists for community modules (`nav-modules-hidden` in localStorage) and could extend to features, but a per-user layer is a view preference, not a switch, and should stay in the browser.
- **Module manifests declaring their feature.** Community modules could carry `"feature": "<id>"` in their manifest so a switched-off feature also hides the modules that extend it.
- **Telemetry on the choices.** The closed-beta value Miha described is knowing which profile turns what on. That needs the usage feedback channel the agency product plan has not specified yet.
