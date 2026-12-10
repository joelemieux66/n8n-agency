# Vendored browser libraries

The browser loads these files from `/vendor/`. Nothing is fetched from a CDN.

- `versions.json` pins each package: version and the tarball hash from the npm lockfile.
- `importmap.json` maps the bare module names to files here. `frontend/index.html` carries the same map inline.
- `licenses/` holds each package's licence file.
- `cm/` and `marked/` are the packages' own ESM builds, unchanged. `monaco/vs` is the `min/vs` folder of
  `monaco-editor` without the `nls.messages.*` locale packs.

Do not edit these files by hand. To upgrade a package, change its version in `versions.json` and run
`node scripts/vendor-browser-libs.mjs --update`. `--check` compares this tree with the pinned packages.

| Package | Version | Licence |
|---|---|---|
| @codemirror/autocomplete | 6.20.4 | MIT |
| @codemirror/commands | 6.11.1 | MIT |
| @codemirror/lang-css | 6.3.1 | MIT |
| @codemirror/lang-html | 6.4.12 | MIT |
| @codemirror/lang-javascript | 6.2.5 | MIT |
| @codemirror/lang-markdown | 6.5.2 | MIT |
| @codemirror/language | 6.13.1 | MIT |
| @codemirror/lint | 6.9.8 | MIT |
| @codemirror/search | 6.7.2 | MIT |
| @codemirror/state | 6.7.6 | MIT |
| @codemirror/streamparser | 6.0.0 | MIT |
| @codemirror/view | 6.43.15 | MIT |
| @lezer/common | 1.5.6 | MIT |
| @lezer/css | 1.3.9 | MIT |
| @lezer/highlight | 1.2.5 | MIT |
| @lezer/html | 1.3.13 | MIT |
| @lezer/javascript | 1.5.6 | MIT |
| @lezer/lr | 1.4.12 | MIT |
| @lezer/markdown | 1.8.1 | MIT |
| @marijn/find-cluster-break | 1.0.4 | MIT |
| codemirror | 6.0.2 | MIT |
| crelt | 1.0.7 | MIT |
| marked | 18.3.0 | MIT |
| monaco-editor | 0.52.2 | MIT |
| style-mod | 4.1.5 | MIT |
| w3c-keyname | 2.2.8 | MIT |
