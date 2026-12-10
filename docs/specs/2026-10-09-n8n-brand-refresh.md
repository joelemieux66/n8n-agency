# n8n brand refresh on the dashboard UI

Status: LANDED 2026-10-09 (branch `feat/n8n-brand-2026`). Source of the brand: `n8n-fde-harness/designer/brand-2026/`
(tokens, logo, typeface; the brand team's Notion and Figma sources win when they disagree).

## Decision

The dashboard carries the n8n brand, October 2026 refresh, as its default look. Dark mode is the default
(the mode the brand names for enterprise deliverables); Light mode is the second built-in theme. The product is
named **n8n Agency** (decided 2026-10-09): the `<title>` and user-visible copy say so, the sidebar shows the
n8n lockup with an `AGENCY` mono capsule beside it. Identifiers are untouched (`ageniusdesk:` storage keys,
`ageniusdesk.*` container labels, `window.AgeniusDesk` module bridge, `AGD_*` env, the package name) and the
installed error-handler workflow keeps its name `Global Error Handler → AgeniusDesk` because n8n instances
already carry it.

## What changed

- **Tokens.** `frontend/css/base.css` `:root` is the Dark column resolved to the app's variables. New
  variables: `--accent-text` (accent as text; Main Accent Pink in dark, Pink 70 in light so it passes 4.5:1),
  `--accent-active`, `--on-accent` (Type/Tertiary Buttons), `--ring`, `--bg-accent`, and
  `--btn-primary-{bg,fg,hover,active}`. Theme JSON recolours the same keys at runtime, as before.
- **Themes.** `frontend/themes/n8n-dark.json` and `n8n-light.json` are the two official modes (the c360
  product-look values and the guessed `n8n-new` palette are gone; `n8n-new` still resolves to `n8n-dark`
  through `LEGACY_THEME_IDS` in the themes router). The vibe themes (cyberpunk, matrix, minimal, default
  dark and light) stay selectable; they received the new keys mapped to their own accent. Default theme
  in `config.get_active_theme` is `n8n-dark`. `css/themes/n8n.css` is folded into the base stylesheets.
- **Typeface.** n8n Baumer is served from `frontend/fonts/` (Uniwidth Regular, Medium and italics; Mono
  Regular and Medium; WOFF2) and declared with `@font-face`; the Google Fonts import is gone, so the UI
  no longer fetches from fonts.googleapis.com. `font-synthesis: none` and every `font-weight: 600|700`
  mapped to 500, because the served family has no bold. Mono is caps only: nav group labels, table
  headers, pills, stat labels, badges, the version string. Base type is 16px root and 14px body with no
  `zoom`.
- **Buttons.** `.btn-primary` is grey (Gray 85, hover Gray 70, pressed Gray 80 in dark; Gray 15 with black
  text in light). `.btn-accent` is the pink accent button with black text, for one action per surface;
  no view uses it yet. Focus is a pink ring on every interactive element. Secondary buttons are hairline
  outlines, danger stays quiet until hover.
- **Logo and favicon.** `frontend/brand/` holds the dark and light lockups and the pink and black symbols.
  The sidebar shows the dark lockup on dark themes and the light one on any theme id ending in `light`.
  The favicon is the pink symbol.
- **Surfaces.** Cards are flat hairline panels; KPI tiles lost the coloured stripes and gradients and keep
  the status colour on the value only. The Monaco theme in Code Lab uses the brand greys and pink.
- **Hex sweep.** The old coral `#ff6d5a` doubled as the error colour and the default instance colour in
  the views. Error usages now read `var(--error)`; the default instance colour and the first swatch are
  `#FF91AC` (a hex, because the views append an alpha suffix). The severity map in Settings > Modules keeps
  a hex for the same reason.
- **Phone width.** The sidebar now collapses off-canvas under 768px (the old rule used `-var()`, which is
  invalid CSS) and a toggle button opens it; the main column drops its sidebar margin.
- **MIME.** `main.py` registers `font/woff2` so the slim image serves the fonts with the right type.

## Verified

Rendered in the local Podman stack (`agd-local`, frontend copied into the running container) on
2026-10-09: Overview, Settings, Code Lab in dark; Overview in light; Overview at 390px. Contrast of the
pairs in use: pink on Gray 95 8.3:1, white on Gray 85 11.8:1, white on Gray 70 5.4:1, black on pink 8.3:1,
Pink 70 on Gray 05 9.6:1, White 70% on Gray 95 8.3:1. Light-mode secondary text uses Black 60%
(4.9:1) instead of the brand's Black 50% (3.2:1); a deliberate deviation for body-size text.

## Follow-up the same day

README, ROADMAP and `pyproject.toml` renamed (PR 4). `brand/`, `site/` and `demo/` restyled with regenerated
logos, social assets, og image and twelve screenshots (see CHANGELOG 2026-10-09, brand assets).

## Open

- The Maker mode (work in progress) is not shipped as a theme.
- Pick where `.btn-accent` belongs (one primary call to action per view).
- `site/public/media/feature-reel-web.mp4` still shows the old UI; re-record it.
- The site has no `node_modules` on this Mac, so the Astro build was not run; run `npm install && npm run build` in `site/` before deploying.
