# AgeniusDesk UI Redesign: Nav + Dashboard

Created: 2026-04-20  
Status: Planned — not yet implemented

## Summary

Make the AgeniusDesk sidebar and dashboard feel like a personal, configurable tool rather than a fixed app shell.

## Changes

### Phase 1 — Quick wins
1. **Rename Notes → Vault** (`index.html`, `app.js`, `notes.js` label strings)
2. **Promote Modules to top-level nav** (out of Settings, into Tools group; route `modules` → `settings-modules.js`)
3. **Nest Sources under Knowledge** (`<ul class="nav-children">` inside Knowledge `<li>`, chevron expand/collapse)

### Phase 2 — Nav interactivity
4. **Collapsible nav groups** — click group header to collapse, persist in `localStorage`
5. **Draggable nav item reordering** — HTML5 DnD, persist order in `localStorage` per group
6. **Module toggle system** — Core modules (Workflows, Errors, Terminal, Knowledge, Vault, Agents) get "Core" badge, no toggle. User-added/optional modules get a CSS toggle switch. Toggling off hides the nav item (does NOT uninstall).

### Phase 3 — Widget dashboard
7. **Widget-based dashboard** — replace static layout with a widget registry (`{ id, title, render() }`). HTML5 DnD reordering. Add/remove via modal. Persist layout in `localStorage`. Reuse `.card` CSS class.
8. **Multiple named dashboards** — Dashboard nav item gets sub-items (same nesting pattern as Sources). Default: "Main". Users can add named dashboards stored in `localStorage`. Each has its own widget layout.

### Phase 4 — New module
9. **Amplify Actor** — new `frontend/js/views/amplify-actor.js`. Sends prompt/query to a configured endpoint (n8n webhook or Apify Actor URL), returns structured dataset in a results table/JSON viewer. Toggleable added module, off by default.

## Critical Files

| File | Change |
|------|--------|
| `frontend/index.html` | Nav restructure (Vault, Modules, Sources nesting, draggable attrs, group headers) |
| `frontend/js/app.js` | Route updates, nav init (drag handlers, collapse state, module visibility) |
| `frontend/js/views/dashboard.js` | Full rewrite to widget registry system |
| `frontend/js/views/notes.js` | Label strings: Notes → Vault |
| `frontend/js/views/settings-modules.js` | Core badge + toggle switch distinction; now a standalone view |
| `frontend/js/views/amplify-actor.js` | New file |
| `frontend/css/base.css` | Sidebar nav-children styles, collapse transitions, drag-over indicator |
| `frontend/css/components.css` | Widget card grip header, add-widget modal |

## Decisions locked in

- **Modules** (not Plugins)
- **Vault** (not Notes)
- Core modules have no toggle; only added/optional modules are toggleable
