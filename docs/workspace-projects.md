Last updated: 2026-11-22

# Workspace to n8n project mapping

On a licensed n8n, projects are the unit of ownership: workflows and credentials live in a team project, users hold a project role. An n8n Agency workspace groups instances. This module ties the two together: each workspace owns at most one team project per licensed instance it holds.

Code: `backend/modules/n8n_projects/router.py`. The mapping is stored in Postgres, in `workspaces.projects_json` (migration 019), written by `workspace_records.set_project` and `remove_project` and read through `config.workspace_project`. Key minting is in `backend/n8n_keys.py`. UI: the Projects button on a workspace in Settings (`frontend/js/views/settings-workspaces.js`).

## IN

- A workspace the request can see, and an instance inside it (`instance_ids_in`). A workspace of another organization, or an instance outside the workspace, is a 404.
- The instance's [capability record](n8n-capabilities.md): `features.projects` decides availability, `key_scopes` decides what the key can do.
- For member reads, the stored owner login ([session transport](n8n-session-transport.md)).

| Scope on the instance key | Unlocks |
|---|---|
| `project:create` | Create a project named after the workspace |
| `project:manageMembers` | Save members |
| `workflow:move` | Move workflows into the project |
| `user:list` | The user list to pick members from |

The modal disables each action up front from these flags.

## Routes

All under `/api/workspaces`. Reads need viewer, writes need operator.

| Route | Does |
|---|---|
| `GET /{workspace_id}/projects` | Per instance in the workspace: the mapped project and what the key allows. No n8n calls. |
| `GET /{workspace_id}/projects/{instance_id}` | Team projects, users, and the mapped project's members and workflows |
| `PUT /{workspace_id}/projects/{instance_id}` | Link: `{project_id}` for an existing team project, or `{create: true, name}` |
| `DELETE /{workspace_id}/projects/{instance_id}` | Unlink |
| `PUT /{workspace_id}/projects/{instance_id}/members` | Replace the member list: `{members: [{user_id, role}]}` |
| `POST /{workspace_id}/projects/{instance_id}/move` | Move workflows in: `{workflow_ids}`; returns `moved` and `failed` per id |

Link, unlink, members and move each write an audit line (`workspace.project.linked`, `.unlinked`, `.members`, `.move`).

## READS

| Data | Request to n8n | Auth |
|---|---|---|
| Team projects | `GET /api/v1/projects?limit=250`, kept when `type == team` | instance key |
| Users | `GET /api/v1/users?limit=250` | instance key (`user:list`) |
| Members of the mapped project | `GET /rest/projects/{id}`, field `relations[{id, email, role}]` | owner session |
| Workflows inside and outside the project | `GET /api/v1/workflows?limit=250&projectId={id}` against `GET /api/v1/workflows?limit=250` | instance key |

## WRITES

| Action | Request to n8n |
|---|---|
| Create project | `POST /api/v1/projects {name}`. When the answer carries no id (n8n 2.37 answers 201 with an empty body), the project is found by name. |
| Set members | `PUT /api/v1/projects/{id}/users {relations: [{userId, role}]}` |
| Move workflow | `PUT /api/v1/workflows/{wid}/transfer {destinationProjectId}`, one call per workflow |

Role mapping:

| n8n Agency role | n8n project role |
|---|---|
| viewer | `project:viewer` |
| operator | `project:editor` |
| admin | `project:admin` |

## Minting a key with the right scopes

n8n freezes a key's scopes when the key is created. `POST /api/n8n/instances/{id}/api-key/mint` (operator; the Mint action on the instance row, shown when an owner login is stored) creates a new key over the owner session and stores it as the instance key.

- Scopes: the fixed list `AGD_KEY_SCOPES` in `backend/n8n_keys.py`, intersected with what `GET /rest/api-keys/scopes` offers on that instance. Scopes the instance does not offer come back in `skipped`.
- Body: `label` (default `n8n Agency`, was `AgeniusDesk` before 2026-11-24; 64 characters at most), optional `expires_days`. When n8n reports the label as taken, a timestamp is appended and the mint is retried once.
- The previous key is deleted on n8n only when n8n Agency minted it (`agd_key_id` on the instance record). A key pasted by hand stays valid in n8n until removed there.
- The raw key is stored encrypted and never returned; the answer carries a hint, the scope count and the fresh capability record.

## ON FAILURE

- Instance unprobed or Community: `support.projects` is `null` or `false`; the link route answers 409 with the reason.
- Key lacks a scope: n8n answers 403, turned into 409 "mint a new key".
- Other n8n errors: 502 with n8n's status and message.
- No owner login, or the login is refused: the member list comes back empty. The modal then lists nobody as a current member.
- Members or move before a project is linked: 409 "Link a project first".
- Member roles the map does not know (`project:personalOwner`, custom roles) are shown locked and cannot be edited in the modal.
- Unlink forgets the mapping only. Nothing on n8n is deleted by this module.

## Limits and not built

- Lists are one page of 250 (projects, users, workflows). There is no paging.
- Membership is a replace, not a diff: the list sent to n8n is whoever is ticked in the modal.
- Members are n8n users picked by hand. Organization members and workspace roles in n8n Agency are not synced to project membership.
- Promotion does not pick the target project. Nothing outside this module reads the mapping.
- Workflow and error reads do not filter by the mapped project when a workspace is active.
- Credentials are not moved.
