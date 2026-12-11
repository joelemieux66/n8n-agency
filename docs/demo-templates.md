# Templates demo

A 10 to 12 minute walkthrough of [templates](templates.md). The story: an agency runs one onboarding workflow for every customer, each on its own n8n instance. It onboards a new customer and finds out when someone changes a copy by hand. It then ships an improvement to the whole fleet without losing anyone's local changes, and can undo all of it.

`scripts/demo-templates.sh` sets up the fleet and plays the parts that happen "off screen": a customer admin editing in n8n, and the builder changing the source on Dev. Everything else you do in the dashboard.

## The fleet

| Instance | Customer | Role in the demo |
|---|---|---|
| Dev | (the agency) | Source of the template |
| tenant-1 | Bluepeak Learning | Live, stays in sync |
| tenant-2 | Harbor Academy | Live; its admin edits the welcome message |
| tenant-3 | Lumen Labs | Live; someone switches its CRM credential |
| tenant-4 | Orchard Health | Live, stays in sync |
| tenant-5 | Vantage Retail | The new customer you onboard |

The workflow is **Customer onboarding (demo)**: a webhook for a new signup, then a welcome message, then a POST to the customer's CRM. It has two customer parameters:

- `crm_url` (required): the customer's CRM webhook.
- `region`: us, eu or apac.

Each tenant has its own placeholder credential, "<Customer> CRM key". The value is a dummy, not a real key, and the workflow never runs during the demo.

Instances are found by name. If yours differ, set `DEMO_SOURCE=...` and `DEMO_TENANTS=a,b,c,d,e`.

## Before you start

```bash
scripts/demo-templates.sh reset --staged
```

This takes about 15 seconds. It does the following:

- Recreates the source workflow on Dev.
- Removes earlier demo copies and the demo template.
- Publishes the template **Customer onboarding** v1 with its two parameters.
- Rolls it out, active, to tenant-1 to tenant-4. Each gets its own values and credential.
- Creates (or refreshes) the template group **Tenants** with tenant-1 to tenant-5, which Act 4 rolls out to. If you already have a group named Tenants that the script did not create, it is left alone; check it holds the five tenants.

tenant-5 is left for you. You can run it again at any time to start over.

Open http://localhost:3000 (or the `PORT` you set), go to **Templates** and open **Customer onboarding**.

## Act 1: one workflow, many customers (1 min)

- The template page shows the copies: 4 in sync, each with its version and an Active state.
- Point at **Customer parameters**: `crm_url` and `region` are the only things that differ per customer.
- Open **tenant-2**. Show its values (`https://crm.harbor.example/...`, `eu`) and its credential, "Harbor Academy CRM key".

> "Same workflow everywhere. What differs per customer is declared, not hand-edited, so it never counts as drift."

## Act 2: onboard a new customer (2 to 3 min)

1. Click **Roll out** and pick **tenant-5**.
2. Under **Customer values**, leave `crm_url` empty and click **Preflight**. tenant-5 is blocked: *Needs a value for: CRM webhook URL.*
3. Fill in `crm_url` = `https://crm.vantage.example/hooks/onboarding` and `region` = `eu`.
4. Open **Choose credentials per instance**. "Vantage Retail CRM key" is already chosen, marked *only one of this type here*. That holds only when it is tenant-5's only Header Auth credential; `reset` prints a note when there are others, and then you pick it by hand.
5. Tick **Activate after deploy**, then click **Preflight** and **Roll out to 1 instance**.

The result is that tenant-5 is created, active and in sync, with Vantage's values and credential.

> "Nothing to copy-paste, and preflight catches a missing value before anything is written."

## Act 3: someone changes a copy by hand (2 min)

Run these in a terminal while you talk:

```bash
scripts/demo-templates.sh customer-edit
```

```bash
scripts/demo-templates.sh switch-cred
```

The first adds a line to Harbor's welcome message on tenant-2. The second switches Lumen's **Notify CRM** on tenant-3 to a "Shared admin key".

Click **Refresh status**:

- **tenant-2** shows Modified, *1 node modified*. Open it and click **Show diff**: the welcome message, before and after.
- **tenant-3** shows Modified, *1 credential switched*. The diff shows "Lumen Labs CRM key → Shared admin key (demo)" by name.
- Both raise a drift alert, which shows on the Overview and in Alerts.

> "Small local tweaks are allowed. They are just never invisible."

## Act 4: ship an improvement to everyone (3 min)

```bash
scripts/demo-templates.sh dev-change
```

On Dev, **Notify CRM** gets a 10 s timeout and 3 retries.

1. On the template page, click **Publish new version** (it reads **Publish v2**). Add the note "CRM call: 10 s timeout, 3 retries". Click **Changes from v1** to show the diff.
2. Click **Roll out** and pick the **Tenants** group.
3. Set **Copies with local changes** to **Update and keep local changes**, and **Canary first** to `1`.
4. Click **Preflight**. Three copies plan *Update*. tenant-2 and tenant-3 plan *Update and keep local changes*. All carry their customer values.
5. Click **Roll out to 5 instances**. Canary first, then the rest.

The result:

- Every copy is on v2.
- tenant-2 keeps Harbor's edited message and stays Modified, still visible.
- tenant-3 keeps its switched credential and stays flagged.
- Every customer's `crm_url` and `region` are untouched.

Then restore tenant-3: open its copy and click **Overwrite with template**. It is back on "Lumen Labs CRM key" and in sync. A snapshot is kept, so even an overwrite can be undone.

> "A fleet update that respects local changes, and puts things back where you decide they shouldn't stay."

## Act 5: undo (1 min, optional)

Go to **Rollouts**, open the v2 rollout and click **Roll back this rollout**. Each of the 5 copies returns exactly to what it was before v2: the same version, values, credentials and hand edits. The template page shows them as v1 with an update available.

## Variant: publish live too

To show publishing and parameter setup as well, start with:

```bash
scripts/demo-templates.sh reset
```

This leaves only the source workflow on Dev (and the Tenants group), with nothing published. Then:

1. Go to **Templates** › **New template**, pick Dev and **Customer onboarding (demo)**, and click **Create template**.
2. Click **Add parameters**:
   - **Notify CRM** › `url` as `crm_url`, required.
   - **Build welcome message** › `assignments.assignments.1.value` as `region`.
3. Click **Save parameters**.
4. Roll out to the Tenants group and fill the values grid. The values are listed in the table above, and in `scripts/demo_templates.py`.

## Commands

| Command | What it does |
|---|---|
| `reset --staged` | Fresh demo: 4 customers live, tenant-5 to onboard |
| `reset` | Source workflow only: publish it yourself |
| `customer-edit` | tenant-2's admin edits the welcome message |
| `switch-cred` | tenant-3's Notify CRM credential is switched to "Shared admin key (demo)" |
| `dev-change` | Dev's source gets a timeout and retries (publish it as v2) |
| `status` | Every copy's state, checked now |

The script runs inside the dashboard container, so you don't need to rebuild after editing it. It only removes what it created:

- the demo template;
- workflows named "Customer onboarding (demo)" that carry the demo's node ids;
- "Shared admin key (demo)" credentials it created itself (their ids are kept in `data/demo-templates.json`); one you made by hand under that name is reused, not deleted.

The per-customer credentials are reused across runs.
