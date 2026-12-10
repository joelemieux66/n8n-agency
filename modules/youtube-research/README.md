# YouTube Research

![YouTube Research module](assets/screenshot.png)

Drop a YouTube link. The module transcribes it, has your configured AI model
write a structured breakdown (and an optional deep dive), and saves the
artifacts into the notes vault under `research/<topic>/`. Bundled with AGD
Enterprise; based on the community `youtube-research` module with the built-in
Research tab's whisper sidecar, deep dive, and folder picker merged in.

## What it does

1. **Transcribe.** Three engines, every path returning the same record:
   - `whisper`: the GPU `youtube-whisper` sidecar (faster-whisper large-v3),
     reached through the host `http.request` bridge on the `whisper` endpoint.
   - `captions`: the `youtube-transcribe` sidecar on the `captions` endpoint
     when granted, else yt-dlp in-process (manual subtitles first, then
     auto-generated).
   The chosen engine is tried first and the other is the fallback, so a busy or
   absent GPU never blocks a run. Whisper is offered in the UI only once its
   endpoint is granted.
2. **Single pass.** Sends the transcript to the configured AI provider and gets
   a dense breakdown: thesis, key concepts, architectures, golden nuggets,
   tools, and how to apply it.
3. **Deep dive (optional).** A second, transcript-grounded pass that extracts
   the depth the summary omits: exact numbers, verbatim command sequences,
   design rationale, quotes, and what the video underspecifies.
4. **Save to the vault.** Each run writes `transcript.md`, `BREAKDOWN.md`,
   `BREAKDOWN-deep.md` (when run), and `meta.json` into
   `research/<destination>/<channel>/<title>/` through the indexed notes API, so
   they are full-text-searchable in the Harness.

## The view

A job list on the left, a detail pane on the right with **Breakdown / Deep
dive / Transcript** tabs and rendered markdown. The toolbar carries the URL,
a **Single pass / Deep dive** toggle, the engine switch, the provider and model
that write the breakdown (from Settings > AI), and the destination folder.
Per run: deep dive, **View in Harness**, download, move, delete.

## Filing: auto-classify or pick a folder

- **Save to: auto-classify** (the default) lets the model pick the best-fit
  topic folder among your existing `research/` folders, or propose a new one,
  and moves the note there out of `_inbox`.
- **Pick a folder** with the in-page picker: browse breadcrumbs, open a folder,
  create a subfolder, and confirm **Save here**. Move uses the same picker.
  Your own folders immediately become both destinations and classify targets.

## Sidecars and endpoints

| Endpoint id | Default base URL | Methods | Timeout |
|---|---|---|---|
| `whisper` | `http://youtube-whisper:8096` | POST | 1800 s |
| `captions` | `http://youtube-transcribe:8095` | POST | 120 s |

Both are declared in the manifest and seeded *pending* at install; confirm
them under Settings > Modules > Upstream endpoints. The sidecars ship in the
repo's `docker-compose.yml` under the `whisper` and `transcribe` profiles. The
module code never holds a base URL or a credential; it names an endpoint id and
`/transcribe`.

## Configuration

- **AI provider:** the Assistant provider, model, and key (Settings > AI), with
  per-run provider and model pickers. A `$REF` key is resolved by the
  conventional secret name (`$OPEN_ROUTER_KEY`, `$OPEN_AI_KEY`,
  `$ANTHROPIC_KEY`).
- **Legacy runs:** on first use in an `in_process` install, the module imports
  rows from the retired built-in's `research_jobs` table once. Imported rows
  keep their text but no artifact path (the old files lived under a host bind
  mount the vault cannot reach).

## Declared capabilities

| Capability | Declared |
|---|---|
| host.http | `whisper`, `captions` (POST, per-endpoint timeout) |
| host.assistant | tool-free completions under isolation |
| network | `*.youtube.com`, `*.youtu.be` (inline captions), `api.openai.com` / `api.anthropic.com` / `openrouter.ai` (in-process LLM calls) |
| filesystem | writes under the vault's `research/` subtree |
| subprocess | none |
| secrets | `ANTHROPIC_KEY` / `OPEN_AI_KEY` / `OPEN_ROUTER_KEY` (optional) |

Filing goes through the notes API rather than raw file writes, so the scanner
reports the declared `research/` write path as an over-declaration (INFO). The
in-process branches of `_host.py`, `store.py`, and `router.py` import the host,
which the scanner reports as HIGH; under `subprocess` or `container` isolation
those branches never run.

## Tests

```
AGD_BRIDGE_URL=http://127.0.0.1:9/x AGD_MODULE_DATA_DIR=<tmp> pytest --import-mode=importlib modules/youtube-research
```

Host-side: `tests/test_youtube_research_module.py` (manifest, scan, endpoint
seeding, legacy import).

## License

MIT, from the community module. See `NOTICES-ageniusdesk-ce.txt` at the repo root.
