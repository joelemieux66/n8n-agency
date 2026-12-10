# n8n Agency — Clickable Demo

A self-contained, **non-wired** mockup of the n8n Agency app. Nothing here talks
to a backend; it runs on seeded sample data so visitors can click through the
product. This is what the marketing site's "Try the live demo" button points to.

- Live: https://ageniusdesk.app
- Marketing site: https://ageniusdesk.com

## What it shows

Two simulated n8n instances (Test, Production) you can switch between. Each ships
its own fake workflows, errors, secrets, and analytics. Screens:

- **Overview** — fleet stats, execution timeline, recent errors, workflow health.
- **Executions / Errors** — grouped errors. Click any error to run a simulated
  **AI root-cause analysis** (root cause, evidence, suggested fix with code).
- **Code Lab** — n8n Code node editor + an AI assistant with canned answers.
- **Secrets** — encrypted secrets store (copy / sync / add are cosmetic).
- **Insights** — execution analytics, hourly timeline, top workflows.

Other sidebar items route to a placeholder pointing back to the Community Edition.

## Stack

Plain static HTML/CSS/JS — no framework, no build step.

- `index.html` — shell + screen scaffolds
- `styles.css` — design system (n8n brand, October 2026, Dark mode; n8n Baumer served from `fonts/`, lockup in `brand/`)
- `app.js` — seed data, render engine, interactivity
- `favicon.svg`, `_headers`

## Deploy

Static Cloudflare Pages project (`ageniusdesk-app`), custom domain
`ageniusdesk.app`.

```
npx wrangler pages deploy . --project-name ageniusdesk-app --branch main
```

Everything is sample data. Do not wire it to a real n8n instance.
