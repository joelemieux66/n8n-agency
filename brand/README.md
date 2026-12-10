# n8n Agency — Brand Assets

n8n Agency carries the n8n brand (October 2026 refresh). The brand itself is owned by the n8n brand team;
the working copy the FDE practice uses (tokens, logo lockups, the n8n Baumer typeface, reference sheets)
lives in `n8n-fde-harness/designer/brand-2026/`, and the rules are in the `n8n-brand` skill. This folder
holds only what is specific to the product.

## Identity

- **Mark:** the n8n symbol, Main Accent Pink `#FF91AC`, on Gray 95 `#191919`.
- **Lockup:** the n8n lockup (pink symbol, wordmark) with an `AGENCY` capsule in n8n Baumer Mono beside it.
  Dark version (white wordmark) for dark backgrounds, light version (black wordmark) for light ones. Never
  pink on pink.
- **Tagline:** The control plane for n8n operators. (`n8n` stays lowercase, also inside caps.)
- **Palette:** Dark mode. Background Gray 95 `#191919`, panels Gray 90 `#242424`, hairlines Gray 85
  `#353535`, text Core White `#FAFAFA`, secondary White 70%, accent `#FF91AC`.
- **Type:** n8n Baumer Uniwidth (Regular, Medium) for display and body; n8n Baumer Mono, always caps, for
  labels and capsules. No weight above 500.

## Layout

| Folder | Contents |
|---|---|
| `logo/` | `n8n-agency-lockup-dark.svg` / `-light.svg` (the composed lockup, Mono embedded as a data URI so the capsule renders without the font installed), `n8n-symbol-pink.svg`, `n8n-symbol-black.svg`, PNG renders of the lockups on their backgrounds. |
| `facebook/` | `fb-profile-500.png` (symbol on Gray 95, circle-safe), `fb-cover-851x315.png` (lockup + tagline, execution-bar motif, raised to clear the centred profile). |
| `instagram/` | `ig-profile-320.png` (symbol on Gray 95). |
| `linkedin/` | `li-logo-300.png` (symbol on Gray 95), `li-cover-1128x191.png` (lockup + tagline, motif kept clear of the bottom-left logo overlay). |
| `fonts/` | n8n Baumer Uniwidth Regular and Medium, Mono Regular as OTF, for scripts that rasterise text (`scripts/readme_gif.py`). |
| `screenshots/` | Product screenshots at 1280x800, dark mode, from the local instance; the same files serve the marketing site (`site/public/screenshots/`). |

## Regenerating

`scripts/readme_gif.py` rebuilds the README animation (`docs/images/readme-demo.gif`) from `screenshots/`; edit its
`SCENES` list to change the order or the captions.

The social PNGs and the lockup renders are HTML pages (lockup SVG + Baumer + the bar motif) screenshotted
at 2x and downscaled with `sips`; the pages are a few lines each and were built in a session scratchpad.
Rebuild them from `logo/` and the harness fonts rather than editing the PNGs.
