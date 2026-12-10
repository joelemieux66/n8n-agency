Last updated: 2026-12-10

# Templates

Build a workflow once, configure it per customer, and update it everywhere. A template is a versioned copy of one source workflow. A rollout writes a version to many instances. Every deployed copy stays linked to its template, so you can see on every copy what is the template's, what is that customer's own configuration, and what someone changed by hand.

Sidebar: Deploy > Templates. Feature `templates` (requires `promote`), on in the Agency, MSP, Enterprise and Everything profiles. Module `backend/modules/n8n_templates/`, migrations 027 to 031.

## Concepts

| Term | Meaning |
|---|---|
| Template | A named source workflow on one instance, published as numbered versions. Editing the source does nothing until you publish |
| Version | The source workflow as captured at publish time, read-only fields stripped |
| Target | An instance, or one n8n project on an instance |
| Copy | The workflow a rollout wrote on one target, linked to its template (one copy per template per instance and project) |
| Group | A named set of targets (whole instances, or projects on them) to roll out to together. An instance can be in several groups |
| Customer parameter | A node field each copy sets for itself (a tenant id, a Data Table id, a webhook path, a base URL) |
| Customer value | One copy's value for a parameter. Empty means the template's value |
| Credential map | Per copy, which credential on its instance each credential of the template points at |
| Rollout | One version written to a list of instances, recorded per target, rolled back as a whole |

## Sync status

Each copy is checked every 10 minutes (`AGD_TEMPLATE_DRIFT_SEC`, floor 60 s, leader-elected) and on Refresh.

| Status | Meaning |
|---|---|
| In sync | The copy is exactly the version it got, with its own values and credentials |
| Local changes | Someone changed the copy on the instance |
| Update available | A newer version exists; the copy is unchanged |
| Local changes + update | Both |
| Missing | The workflow was deleted on the instance |
| Unreadable | The instance did not answer, or is no longer registered |

What counts as a local change: any node added, removed or changed (type, version, parameters, flags, notes), connections, workflow settings, the name, and a credential switched to another one on the instance. What never counts: node ids and canvas positions, pin data, the instance's error workflow, settings n8n itself drops or fills in on write, the "Managed by n8n Agency" note, the copy's customer values, and the credentials picked for it.

A credential slot the template could not map (the copy still pointed at the source's id) that someone then sets on the instance is not drift: the copy's credential map learns it.

The diff of a copy lists each changed node field by field (code and prompts as a line diff), each switched credential, and draws the workflow with changed nodes coloured. Copies that drift or disappear also show:

- in the Workflows list: a `TEMPLATE`, `DRIFTED`, `UPDATE` or `MISSING` pill on the copy, and `TEMPLATE SOURCE` with the drifted count on the source workflow. A click opens that copy's diff;
- on the Overview: the "Drifted from template" tile;
- as alerts through Settings > Alerts routing: medium when a copy drifts, high when it is deleted. Each opens once and closes with a "recovered" message when the copy is back in sync, pinned, untracked, rolled back or its template deleted.

## Customer parameters

On a template, Customer parameters > Add parameters. Pick a field from the latest version's nodes; when other fields hold the same value (the same Data Table id in two nodes), the editor offers to set them too, ticked by default. Give it a label and a key, and mark it required if every customer must supply their own.

- The source workflow keeps its own value. It stays runnable, and that value is the default for a copy without one.
- Values are given in the rollout wizard (one row per instance) or in a copy's panel. A value given in the wizard is saved on the copy; empty keeps the copy's saved value.
- A copy's values are kept when it moves to a new version. A version that removes a parameter's field is reported at publish; edit the parameters to drop it.
- A target missing a required value is blocked at preflight.
- "Save and apply to this copy" writes the new values at once, on the copy's own version, as a merge: local edits stay. If someone also edited that very field on the instance, nothing is written and the conflict is shown. The values are saved only when the write succeeds.
- Adopting a copy as a version puts the template's values back in, so one customer's values never become everyone's default.
- A field that holds a number or true/false accepts only a number or true/false; the value is converted when it is written.

## Credentials

The wizard's "Choose credentials per instance" loads, for every target, the credentials the version uses and the instance's credentials of the same type. Each is preselected with the copy's current credential, a match found on the instance (a credential the Secrets mirror created there), or the only credential of that type on the instance (marked *only one of this type here*; it is written only if you keep it). Anything left Unresolved is written as it is and the copy stays inactive; "Create credentials from Secrets" can create the missing ones from the Secrets store (install operators only).

A copy's panel has the same picker for that copy alone: which nodes use each credential, what it points at now (set, not set, or a credential that no longer exists), and "Save and apply to this copy", with an option to activate the copy once nothing is unresolved (it can also activate an inactive copy whose credentials are already set, without changing any). A merge moves only the references re-picked here and keeps a credential someone switched by hand, even on a node the new version changed; that copy stays flagged until Overwrite puts the mapped credential back. Instances whose API does not list credentials (`GET /api/v1/credentials`) get an id field.

## Error workflow

A workflow's error workflow is a workflow id on its own instance, so a copy never gets the source's. A rollout sets each copy's error workflow to:

1. the one someone set on the copy on its instance, if any (kept from rollout to rollout);
2. else the instance's Global Error Handler, the workflow n8n Agency installs on each instance;
3. else none. Preflight says so.

The error workflow is never a local change. Copies written before 2026-12-08 may still hold the source's id: they carry an `error workflow from source` chip (filter: Error workflow from source), and their next update or rollout replaces it, even when the copy is otherwise in sync. A copy on the latest version has a "Fix error workflow" button in its panel.

## Templates that call other workflows

A template carries the workflows its root calls and the Data Tables its nodes use. The template page lists them under **Workflows in this template**.

- **Called workflows.** At publish, every workflow the root calls through an Execute Workflow node or a Call n8n Workflow tool is captured with it, and the workflows those call, up to 25 (`AGD_TEMPLATE_BUNDLE_MAX`). A call whose workflow is chosen by an expression cannot be known in advance: publish names the node and leaves it as it is, so it still points at whatever the expression picks on each instance. An n8n (API) node that names a workflow by id is flagged the same way and keeps the source's id. A called workflow missing on the source stops the publish.
- **Data Tables.** The schema (name and columns) of each Data Table the template's nodes use is captured. A Data Table node whose table is chosen by an expression is not captured or rewritten, like an expression call. A rollout uses a table of the same name on the instance, or creates it; if that table is later recreated under the same name, the next rollout points the copies at the new one. An existing table is never changed; preflight and the result say if it lacks columns. Tables a rollout created stay when it is rolled back, since they may hold rows by then.
- **Error workflow.** "Copies' error workflow" picks what each copy's error workflow is: the instance's own error handler (the default, see below), the template's error workflow deployed with it (the source's error workflow becomes part of the template), or none.

Each copy gets its own copy of every workflow, with every reference rewritten to that instance's ids: the Execute Workflow and tool nodes, the Data Table nodes, the error workflow, and a sub-workflow's list of allowed callers (callers outside the template are dropped from it). A rollout writes the workflows a copy needs, the ones it calls first, then the root, and either all of them land or none: any refusal rolls back what that rollout wrote on the instance.

Drift covers every workflow: a change in a called workflow counts toward the copy's changes and shows in its panel with its own n8n link, and a deleted one makes the copy *missing*; the next rollout recreates it. A called workflow with local changes holds the whole copy in "skip" mode; "merge" merges each workflow on its own, and a conflict in any of them writes nothing. Adopt brings every workflow back, with ids mapped back to the source's. A customer parameter can set a field in a called workflow.

A workflow belongs to one template: a second template that would carry a workflow another template already has is refused at publish. The options apply from the next published version; a template created before 2026-12-09 has them off until you turn them on.

## Rolling out

1. Roll out on a template. Pick the version, the instances (each means all of its team projects), projects and groups, and what to do with copies that have local changes: skip and report, update and keep local changes, or overwrite (a snapshot is kept).
2. Fill in customer values and, if needed, credentials per instance.
3. Preflight writes nothing and says, per target, what would happen and what blocks it.
4. Roll out. Targets run a few at a time (In parallel); Canary first runs that many targets and stops the rest if one fails.

Every target is a promotion run with a snapshot. Rollback on a rollout restores replaced workflows, deletes created ones, and puts each copy's link (version, values, credentials) back as it was.

Rules that always hold:

- The source workflow is never a target: the source instance without a project is skipped, and so is the project the source lives in. Its other projects can be targets.
- A same-named workflow that is not linked to the template is not taken over unless you allow it.
- A live workflow is never replaced by a version whose credentials have no match on that instance.
- A pinned copy is skipped by rollouts and raises no drift alert.
- One rollout per template runs at a time. Update, Save values and Save credentials on a copy are rollouts too, and a rollback holds the template the same way, so a second one is refused with "Another rollout of this template is running" (or "A rollback ... is in progress") until the first finishes. Save values and Save credentials also refuse if the copy moved to another version after you opened it.
- A rollout interrupted by a restart is marked halted after about 90 seconds without a heartbeat; its unfinished targets read "Interrupted by a restart", and Roll back undoes what it had written, including a target cut off mid-write (its promotion run is stored before the write). A template cannot be deleted while a rollout or rollback of it runs.
- "Update and keep local changes" is a three-way merge per node and per parameter key. Both sides changing the same field is a conflict: nothing is written.

Every workflow on the page links to its n8n editor (`n8n ↗`): the source, each copy, and each target of a rollout once it has written. The address is the instance's login address if one is set, else its API address.

## Projects

An n8n instance can hold the same template more than once, one copy per n8n project, so one customer's instance can run it in both its Sales and its Ops project, each with its own values and credentials.

- A copy goes only to a project you pick. Ticking an instance in the rollout wizard deploys to **all of its team projects**, never its personal project; the wizard says so above the instance list. Open **Projects** under an instance to pick some of its team projects, or **Personal project**: the API key owner's, where n8n puts a workflow created without a project. The personal entry is there even when the instance cannot list team projects (Community edition, or a key without `project:list`). Other users' personal projects are not offered; when the instance can list its projects, the API refuses one named by id.
- An instance picked as a whole that has no team projects, or cannot list them, yields no target. Preflight shows a note for it and the rest of the rollout goes ahead; a rollout where nothing is left is refused.
- A group holds whole instances (all their team projects), team projects and personal projects the same way (Groups tab, **Projects** under an instance). A group made before this change that holds a whole instance now means that instance's team projects, not its personal project; edit the group and pick **Personal project** to keep deploying there. A copy's group label follows the same rule.
- Copies made before projects (no project) are the personal-project copies: they are updated when the personal project is picked.
- Each copy lives in its project: the workflow is created there (`projectId` on create; on an n8n version without it, the workflow is created and then moved with `PUT /workflows/{id}/transfer`), and so are the workflows it calls and Data Tables it creates. A Data Table is reused by name only within the same project. If a copy deployed without a project has since been moved into a team project, workflows and tables a later version adds are created in that team project, next to it.
- "Take over same-named workflows" and the same-name check look only inside the copy's project. A workflow of that name in another project is not a clash. For an instance target that is the key owner's personal project: the copy's own project once it exists, else the one personal project the key sees; when that cannot be told (no projects API, or a key that sees several personal projects), the whole instance is checked, as before.
- Credentials: a copy in a project can only use credentials shared with that project. "Create credentials from Secrets" creates them in the copy's project, and a credential created for one project is not reused in another. Picking existing credentials lists all of the instance's credentials; pick one shared with the project.
- The source instance can be a target: its other projects are, the project the source workflow lives in is not. The source's project is recorded at each publish, and read from n8n before a rollout for a template published before 031. While it is unknown, every target on the source instance is skipped. A rollout never writes the source workflow itself, nor a workflow the template carries, on the source instance, whatever the target.
- Customer values and credential picks are per target. A value or pick given for the instance applies to each of its projects unless the project has its own. In the values CSV, `instance_id` is an instance id or `<instance id>:<project id>`.
- Projects come from `GET /api/v1/projects`. Team projects need a paid n8n plan (Cloud Starter and up, self-hosted Business or Enterprise) and an API key with the `project:list` scope; otherwise the picker says why and offers only the instance's personal project; ticking the instance as a whole yields no target there.

## Single copy actions

| Action | Effect |
|---|---|
| Update | Bring the copy to the latest version, keeping local changes |
| Overwrite with template | Replace the copy with the version, its values and credentials (snapshot kept) |
| Adopt into template | Publish the copy, local edits included, as the next version; credentials map back to the source's ids, customer values back to the template's |
| Pin / Unpin | Allow the copy to differ; rollouts skip it |
| Stop tracking | Unlink; the workflow stays on the instance as it is |

## API

See [`api-reference.md`](api-reference.md#templates-apitemplates). Reads need viewer and writes operator; the role each route checks on the instances it touches differs (viewer on the source to publish, operator on each target to roll out), and is listed per route there. The template and group lists are the org's; a member held to some workspaces sees only what their instances reach.

## Storage

Postgres `instance_groups`, `instance_group_members`, `workflow_templates` (with `parameters`), `workflow_template_versions`, `template_links` (with `project_id`, `cred_map`, `baseline`, `params`, `bundle_state`; unique per template, instance and project), `template_rollouts`, `template_rollout_targets`. See [`database-schema.md`](database-schema.md). Writes to n8n are recorded in `promotion_runs`.
