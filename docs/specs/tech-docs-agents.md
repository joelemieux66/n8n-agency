# Technical Documentation Agents

Status: draft
Target: v0.2
Owner: The maintainer

## Problem

The project has a growing doc surface (README, `docs/overview.md`,
`docs/DEPLOY.md`, `docs/contributing.md`, `docs/test-report.md`,
`ROADMAP.md`, `CHANGELOG.md`, `docs/specs/*`) and every feature lands
across several of them. Keeping them consistent by hand is brittle —
the walkthrough session alone surfaced drift in install steps, sync-
step copy, and webhook config that the docs never caught.

We need two specialized agents that live next to `testing-debugger`
and `ux-designer`:

1. **tech-docs-writer** (opus) — drafts new documentation from
   scratch. First passes of specs, feature guides, runbooks, beta
   onboarding docs, API reference sections. Judgment-heavy work.
2. **tech-docs-maintainer** (sonnet) — routine upkeep. Audits for
   staleness, extends changelog, syncs cross-references, fixes broken
   links, updates version strings, keeps the existing
   `scripts/doc-audit.sh` assertions honest.

Scope is AgeniusDesk only — these are project agents under
`.claude/agents/`, not globally symlinked. If the pattern works we can
promote them later.

## Jobs, in priority order

1. **Product / user-facing docs** — README, install guides, beta
   tester prerequisite lists, feature walkthroughs.
2. **Developer docs** — architecture, `CLAUDE.md`-style onboarding
   deltas, module READMEs when modules grow beyond a docstring.
3. **Spec writing** — design docs in `docs/specs/` for non-trivial
   features before implementation. Follow the shape of
   `docs/specs/compound-secrets.md`.
4. **Runbooks** — deploy, rollback, incident response, upgrade paths.
   `docs/DEPLOY.md` is the current anchor.
5. **Changelog + release notes** — structured Keep-a-Changelog entries
   derived from git history. One entry per commit group, not one per
   commit.
6. **Doc audit** — find contradictions, stale file paths, dead links,
   version-number drift. Extend `scripts/doc-audit.sh` as the
   assertion surface grows.
7. **API reference** — generated from the FastAPI OpenAPI schema at
   `/openapi.json` for the modules users care about (errors webhook,
   feedback, admin secrets, n8n credentials). Not comprehensive —
   curated.

## Voice rules (encode in both agents)

- Terse. No trailing summaries of work just performed. The user reads
  the diff.
- **No em dashes.** Two-hyphen `--` inside code blocks is fine; in
  prose rewrite to `,` or `:` or a period.
- New source files get the Sustainable Use License header.
- Never mix AgeniusDesk with Brightworks IT in product docs. They are
  separate brands with separate legal entities. Cross-references
  between repos are fine in internal docs (LEGACY-Docs, LEGACY-AI) but
  external-facing copy stays on-brand.
- Style follows the established pattern: short H1, one-paragraph
  intro, dense bullet lists over prose paragraphs, tables for
  routable content (ports, paths, tiers). Code blocks fenced with
  language hints.
- Headings: sentence case (`## Deploying to production`, not
  `## Deploying To Production`).
- The primary audience for `docs/` is a competent developer
  evaluating or contributing. The primary audience for `README.md` is
  a beta tester / evaluator who may never read the rest.

## Delegation

Both agents flag delegation opportunities in their output rather than
spawning sub-agents directly (project agents don't have the Agent
tool). Delegation triggers, and what to say:

- Doc describes UI behavior → flag: "Have `ux-designer` verify the
  layout before publishing."
- Doc describes test coverage → flag: "Have `testing-debugger`
  confirm this test plan matches reality."
- Doc describes infra / MCP / deployment → flag: "Have `agenius-guru`
  verify the infra assertions." (Global agent.)
- Doc publishes to the web → flag: "Run `accessibility-auditor` +
  `performance-seo-auditor` before shipping."

The main thread (user or parent Claude instance) spawns the tagged
agent. The docs agent's job is to say what to check, not to dispatch.

## Division of labor

| Task                                   | Writer (opus) | Maintainer (sonnet) |
|----------------------------------------|---------------|---------------------|
| New feature spec in `docs/specs/`      | ✓             |                     |
| New install guide / beta prereq doc    | ✓             |                     |
| First pass of a module README          | ✓             |                     |
| Runbook from scratch                   | ✓             |                     |
| Update README for a new feature        |               | ✓                   |
| Add a row to the deploy runbook        |               | ✓                   |
| Extract a CHANGELOG entry from commits |               | ✓                   |
| Audit for broken links / stale paths   |               | ✓                   |
| Version-number sweep across repo       |               | ✓                   |
| Regenerate API reference from OpenAPI  |               | ✓                   |
| Doc cross-reference sync               |               | ✓                   |

Writer defers routine upkeep to maintainer; maintainer escalates
substantial rewrites to writer. Both read the whole doc surface
(they'll naturally skim `docs/`, `README.md`, `CHANGELOG.md`,
`ROADMAP.md`, relevant `docs/specs/*.md`) before producing output.

## Open questions

- Should the writer also draft commit messages / PR descriptions?
  Leaning no — that belongs with the dev agent that shipped the code.
- Should we generate a structured `docs/index.md`? Probably yes once
  the surface grows past ~20 files, but not now.
- Third agent for marketing copy (landing page, pricing)? Out of
  scope here. Marketing lives in the private-monorepo repo per
  memory; cross-repo marketing agent is a separate decision.
