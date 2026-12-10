# Template bundles: a template with its sub-workflows and error workflow

Status: BUILT. Phase 0 built 2026-12-08 (the copy's error workflow comes from its own instance); phases 1 to 3 built
2026-12-09. Where the build differs from the design below, "As built (2026-12-09)" at the end says how and why;
it wins over the sections above it.
Date: 2026-12-08
Owner: A contributor
Scope: `backend/modules/n8n_templates/`, `backend/modules/n8n_promote/` (rollback order), `frontend/js/views/templates.js`, migration 030.

## What it is

A template today is one workflow. A real automation is usually several workflows: a main flow, the
sub-workflows it calls through Execute Workflow or a Call Workflow tool, and the error workflow its settings
name. All three refer to each other by workflow id, and every instance has its own ids.

A bundle makes the template version capture the main workflow and the workflows it refers to. Each copy
gets its own copy of every member, and the ids are rewritten to that instance's ids, in the same way the
credential map rewrites credential ids today. Drift checks, merge, adopt and rollback then cover every
member, not only the main workflow.

## The problem, measured on 2026-12-08

Nothing in `n8n_templates/` or `n8n_promote/` reads or rewrites a workflow id inside a definition
(`grep executeWorkflow|toolWorkflow|callerIds` finds nothing). What happens today:

| Reference in the source | What a copy gets | What Agency reports |
|---|---|---|
| Execute Workflow node, `workflowId` | the source's sub-workflow id: nothing on the target, or another workflow that happens to have that id | in sync |
| Call n8n Workflow tool (`@n8n/n8n-nodes-langchain.toolWorkflow`), `workflowId` | the same | in sync |
| `settings.errorWorkflow` | the source's error workflow id | in sync: `fingerprint.py` drops `errorWorkflow` from the comparison, but the deploy still writes it |
| `settings.callerIds` on a sub-workflow | the source's caller ids, so the sub-workflow refuses its real caller | not compared |

A live case on the local stack: the template "DevOps — MCP: Enrichment Server" (`5a7159f651c9466f`, source Dev)
has `settings.errorWorkflow = zyp7cVplnCezN8OF`, an id from Dev. Its copies on tenant-1 and tenant-4 were
stored with that same id (link baselines `4d6cd649be4d4215`, `22919ac45e474134`). Errors from those copies go
to whatever tenant-1 and tenant-4 have under Dev's id, which is almost certainly nothing. Every copy reads
"in sync".

None of the six templates on the local stack calls a sub-workflow yet, so the Execute Workflow case has no
live example here; the fleet simulator stores whatever is sent, so it can reproduce it at scale.

## References a workflow makes to other workflows

| Where | Shape | Handling |
|---|---|---|
| `n8n-nodes-base.executeWorkflow`, `parameters.workflowId`, `source` `database` (the default) | v1: a string id. v1.1 and later: a resource locator `{"__rl": true, "value": "<id>", "mode": "list" \| "id", "cachedResultName", "cachedResultUrl"}` | rewritten |
| `@n8n/n8n-nodes-langchain.toolWorkflow`, `parameters.workflowId`, `source` `database` | resource locator, as above | rewritten |
| `settings.errorWorkflow` | a string id | by the template's error workflow policy (below) |
| `settings.callerPolicy = workflowsFromAList`, `settings.callerIds` | comma-separated ids | each id in the bundle rewritten; any other id dropped with a note |
| `workflowId` given as an expression (`={{ ... }}`) | not knowable before run time | never rewritten; flagged at publish and at preflight |
| Execute Workflow with `source` `parameter`, `url` or `localFile` | no workflow id | nothing to do |
| `n8n-nodes-base.n8n` node operations that take a workflow id | a string or resource locator | flagged, not rewritten (managing workflows is not calling them) |

`cachedResultUrl` holds `/workflow/<id>`; it is rewritten with the id. `cachedResultName` is set to the
member's name on the target. Step 1 confirms these shapes against the node definitions of the n8n versions the
fleet runs (2.x), since node versions move.

## Design

### Members

A bundle is the **root** (the template's source workflow, as today) plus **members**: every workflow the root
refers to through the rewritten references above, found by walking them transitively on the source instance.
The walk stops at workflows already found, so cycles end, and refuses a bundle of more than 25 workflows
(`AGD_TEMPLATE_BUNDLE_MAX`).

A member's **key** is its source workflow id; it never changes for the life of the template. Each member has a
role: `sub` (called by Execute Workflow or a tool) or `error` (named by `errorWorkflow`).

A template has a **bundle option**, `include_subworkflows`, on by default for templates created after this
ships. A template created before keeps behaving as now until a version is published with the option on.
Publishing a root that refers to workflows while the option is off is allowed, with a warning that lists them.

### Error workflow policy

Per template, one of:

| Policy | A copy's `errorWorkflow` |
|---|---|
| `instance` (default) | the instance's own "Global Error Handler → AgeniusDesk" if Agency installed one there (found as `errors/router.py` `_find_handler` does), else unset, with a note at preflight |
| `bundle` | the copy's own copy of the source's error workflow, as a member with role `error` |
| `none` | unset |

The default sends a copy's errors to Agency through the handler every instance already gets
(`install_handler_into` runs on instance create), which is what an agency wants in most cases. Under `bundle`
several templates may name the same error workflow; see "Shared members".

### Storage (migration 030)

- `workflow_template_versions.members` TEXT, default `'[]'`: `[{key, role, name, definition, fingerprint}]`,
  each definition stripped like the root's (`definition_from_export`). The version's `fingerprint` becomes the
  hash of the root's canonical form plus each member's key and fingerprint, so a change to any member is a new
  version.
- `workflow_templates.bundle` TEXT, default `'{}'`: `{include_subworkflows, error_workflow: instance|bundle|none}`.
- `template_links.wf_map` TEXT, default `'{}'`: member key to the target's workflow id, this copy's equivalent
  of `cred_map`. The root is not in it; it stays `template_links.workflow_id`.
- New table `template_link_members`: `(link_id, member_key, workflow_id, deployed_fingerprint, baseline,
  status, change_count, status_detail, checked_at)`, primary key `(link_id, member_key)`, cascade on the link.
  Per-member drift lives here; the link's own status rolls it up (the worst of root and members) so the copies
  table, badges, alerts and the Overview tile keep working without change.
- `NNN_rollback.sql` drops the table and the columns.

### Canonical form

`fingerprint.canonical` gains an optional id map. Before hashing, every rewritten reference that points into the
bundle is replaced by its member key, in both the template's definitions and a copy's. A copy whose
Execute Workflow node points at its own sub-workflow then matches the template, and a copy someone repointed at
another workflow shows as a local change ("Call sub-workflow: now points at a workflow outside the template").
A reference outside the bundle is compared as it is. `errorWorkflow` stays out of the comparison under
`instance` and `none`, and is compared through the map under `bundle`.

### Deploying one target

`deploy_to_target` runs the whole bundle for one instance, as one unit:

1. Read the copy's root and members (when linked) and compute local changes for each.
2. Apply customer values (phase 2 lets a parameter name a member) and build one credential map over the union
   of the bundle's credentials (`_cred_map_for` over every definition).
3. Order: members before the root, callees before callers (a topological sort of the reference graph). Create
   each member that has no copy on the target yet, so every id is known; then write each member with its
   references rewritten through `wf_map`, then the root. A cycle (A calls B, B calls A) works the same way:
   all missing members are created first, then all are written.
4. After the root exists, write the `callerIds` of members that name it, since the root's target id was not
   known before.
5. The marker note goes on every member, saying which template it belongs to and that it is a member.

Name clashes, the live-workflow credential guard, skip/merge/overwrite and pinning apply per member as they do to
the root today. A merge conflict in any member blocks the whole target. Members are activated only if their source
member is active (sub-workflows and error workflows run without being active).

**All or nothing per target.** Every write is an item of the target's one promotion run, as today. If a write
fails part way, the items already written in that run are rolled back before the target is marked failed, so an
instance never holds half a bundle. `promote.rollback` gains a reverse order (the last item written is undone
first), so a root is restored before the sub-workflows it calls are removed.

### Preflight, drift, single copy actions

- **Preflight** lists, per target, the action for each member ("create Normalize address, update Main flow"),
  references it cannot rewrite (expressions), and the error workflow it will set.
- **Drift** checks every member; the copy's diff panel shows one section per member with its own n8n link
  (the `workflow_url` added on 2026-12-08), and a missing member makes the copy `missing`.
- **Update, Overwrite, Pin, Stop tracking** act on the whole bundle. Stop tracking leaves every member on the
  instance.
- **Adopt** publishes the copy's root and members as the next version; ids map back through `wf_map` to member
  keys, credentials and customer values back as today.
- **Rollback** of a rollout puts `wf_map` back with the rest of the link snapshot (`_link_snapshot`).

### Shared members

Two templates may call the same helper. In phase 1 a workflow is a member of at most one template per source
instance: publishing a second template whose bundle includes a workflow another template already owns is refused,
naming the other template. The cleaner model, a template that depends on another one so that one copy of the
helper serves both, is an open question; it is deliberately not in phase 1.

## Phases

| Phase | What | Size |
|---|---|---|
| 0 | **Built 2026-12-08.** Stop writing the source's `errorWorkflow` to copies: apply the `instance` policy (the instance's own handler, else unset) to every rollout, and report existing copies whose `errorWorkflow` is an id from the source. A fix on its own, no bundles needed | small |
| 1 | **Built 2026-12-09.** Members for `executeWorkflow` and `toolWorkflow`: discovery at publish, migration 030, rewrite, ordered deploy, all-or-nothing per target, reverse rollback, member drift, preflight and diff per member, `callerIds` | the bulk |
| 2 | **Built 2026-12-09.** Error workflow policy `bundle`; customer parameters on member nodes; adopt with members; the template page's "Workflows in this template" list | medium |
| 3 | **Built 2026-12-09.** Data Tables a bundle uses: create the table's columns on the target and map `dataTableId` like a workflow id (today a customer parameter covers it). Only if the n8n Public API on the fleet's versions can create tables | depends on n8n |

## Tests

- Rewrite of every reference shape: string id, resource locator in `list` and `id` mode with cached fields,
  `toolWorkflow`, `callerIds`, an expression left alone and flagged.
- Discovery: transitive members, a cycle, a bundle over the cap, a reference to a missing workflow on the source.
- Deploy with the `FakeN8n` fixture in `tests/test_templates.py`: first rollout creates members before the root
  and the root's nodes point at the target's ids; a second rollout updates in place; a member write failing part
  way leaves nothing on the target; rollback removes the root first.
- Drift: a copy repointed at another workflow is a local change; a deleted member makes the copy missing; ids
  that differ only because they are per instance are not a change.
- Phase 0: a copy's `errorWorkflow` is the instance's handler or unset, never the source's id.
- Fleet simulator: a bundle template rolled out to 1000 simulated instances within the same time budget as a
  single workflow, times the member count.

## Open questions

1. Template dependencies for shared helpers: worth it, or is "one owner per helper" enough for real agencies?
   Built: one owner per helper (the proposal). Template dependencies stay open.
2. ~~Should a member keep its source name on the target?~~ Built: it keeps its source name. The marker note on it
   names the template; the `managed-by-agency` tag only says Agency manages it (every template's copies carry it).
3. ~~Execute Workflow by expression?~~ Built: warn only. Publish lists each such node in `bundle_notes`; the
   reference is neither followed nor rewritten.
4. Is 25 the right cap? Built with 25 (`AGD_TEMPLATE_BUNDLE_MAX`); revisit with real templates.
5. ~~Phase 0: one-click fix or report only?~~ Decided 2026-12-08: both. Flagged copies are fixed by their next
   update or rollout (even when otherwise in sync), and a copy on the latest version has "Fix error workflow".
   Phase 0 also keeps an error workflow set on the copy's own instance, which the policy table above did not say.

## As built (2026-12-09)

Code: `backend/modules/n8n_templates/bundle.py` (pure: find and rewrite references, callee-first order, version
fingerprint), `service.py` (`_capture_bundle` at publish, `_plan_members` / `_write_member` and the bundle branch
of `deploy_to_target`, `_member_status` for drift, `_adopt` with members), `params.py` (`workflow` on a field),
`router.py` (`PUT /api/templates/{id}/bundle`, `contents` on the template read, members on a copy's read),
`frontend/js/views/templates.js`. Tests: `tests/test_templates_bundle.py` (23).

Where it differs from the design above:

- **Storage.** No `wf_map` column and no `template_link_members` table. One column on the link,
  `template_links.bundle_state` (TEXT JSON): `{members: {key: {workflow_id, name, role, baseline,
  deployed_fingerprint, template_fp}}, tables: {source table id: target table id}}`. Per-member drift is computed
  on each check and rolled into the link's own status and `status_detail.members`, so the copies table, badges,
  alerts and the Overview tile needed no change. Versions gained `members` and `tables` (TEXT JSON); templates
  gained `bundle`. `promotion_run_items` gained `seq BIGSERIAL`: item ids are random, and the reverse-order
  rollback needs the write order. All in migration 030, with `030_rollback.sql`.
- **Canonical form.** `fingerprint.py` is unchanged. A copy's baseline is the template definition with the bundle's
  ids already rewritten to that copy's ids, as n8n stored it, so the existing comparison sees per-instance ids as
  equal and a repointed reference as a change. No id map inside `canonical`.
- **Bundle options.** `{include_subworkflows, data_tables, error_workflow}`. New templates start with both on and
  `instance`. A template made before 030 reads as all off and deploys exactly as before until someone turns
  bundling on and publishes. The options take effect at the next publish, since they decide what a version captures.
- **Deploy order.** Members are written callees-first, each already rewritten with every id known so far; ids not
  known yet (the root's, a member created later in a cycle) stay as source ids and the caller lists keep them. After
  the root is written, one pass rewrites any body that still names a source id, and any untouched member that still
  names a member recreated in this run. Then the link stores every member's baseline.
- **All or nothing.** Any failure after the first write (a member refused, the root refused, the id pass) calls
  `promote.rollback(run_id)`, which now undoes items newest first. Data Tables created by the run are not deleted
  on rollback (they may already hold rows); the guide says so.
- **Skip, merge, overwrite per member.** A member is written when its template definition changed
  (`template_fp`), a credential it uses was re-picked, or it is new. A member with local changes holds the whole
  target in skip mode (only if the version changes it); merge is a three-way merge against the member's baseline,
  and a conflict in any member blocks the target. A member the new version no longer carries is left on the
  instance and dropped from the link.
- **Data Tables.** At publish, `GET /api/v1/data-tables/{id}` on the source captures the name and columns. At deploy,
  a table with the same name (case-insensitive) on the target is used, with a note if it lacks columns (never
  altered); otherwise `POST /api/v1/data-tables {name, columns: [{name, type}]}` creates it (shape checked against
  the n8n 2.45 OpenAPI on Dev). The Data Table node's `cachedResultUrl` is dropped on rewrite (it carries a project id).
- **Customer parameters on members.** A parameter field may carry `workflow` (the member key). The parameter
  picker lists members' fields grouped by workflow.
- **Source status.** "Source matches vN" also re-reads each member and reports any that changed on the source.
- **Live check, 2026-12-09.** A Dev workflow calling 2 sub-workflows that use 2 Data Tables rolled out to
  tenant-5: every Execute Workflow and Data Table reference pointed at tenant-5's ids, the error workflow at
  tenant-5's handler, the copy read in sync; rollback removed all three workflows.
