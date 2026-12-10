# youtube-transcribe

Local-compute YouTube transcript fetcher for AgeniusDesk. Drop-in replacement for a cloud Apify YouTube scraper actor when you want to keep transcripts on your own iron.

## Why this exists

The Apify actor uses residential proxies so it scales to bursts and never sees an `IpBlocked` from YouTube. That costs cloud compute per call. For the maintainer's personal research workflow (paste a URL, get a transcript, ad-hoc), local compute is free and the home IP can handle one-at-a-time fetches if you don't burst-hammer it.

Both this service and the Apify actor return the same dataset-record shape, so the n8n workflow can swap between them by changing one URL.

## Run

```
docker compose --profile transcribe up -d youtube-transcribe
```

Health check: `curl http://10.99.0.15:8095/healthz`

## Use

```
POST http://10.99.0.15:8095/transcribe
Content-Type: application/json

{
  "url": "https://youtu.be/7huCP6RkcY4",
  "languages": ["en"],
  "backend": "yt-dlp",
  "include_segments": true
}
```

Response (success):

```json
{
  "video_id": "7huCP6RkcY4",
  "url": "https://www.youtube.com/watch?v=7huCP6RkcY4",
  "title": "I Built Self-Evolving Claude Code Memory...",
  "channel_title": "Cole Medin",
  "channel_id": "UCx...",
  "duration_seconds": 1164,
  "view_count": 130171,
  "like_count": 2989,
  "tags": ["..."],
  "transcript": {
    "language": "en",
    "language_code": "en",
    "is_generated": true,
    "backend": "yt-dlp",
    "text": "Let's face it, every week...",
    "segments": [{"start": 0.0, "duration": 4.2, "text": "..."}]
  },
  "transcript_error": null,
  "source": "video",
  "scraped_at": "2026-05-18T..."
}
```

Response (failure):

```json
{
  "video_id": "...",
  "url": "...",
  "title": null,
  "transcript": null,
  "transcript_error": "IpBlocked: YouTube is blocking requests from your IP...",
  "source": "video",
  "scraped_at": "..."
}
```

## Backends

| Backend | When to pick |
|---|---|
| `yt-dlp` (default) | Most resilient. Returns video metadata as well (title, channel, view count). Slightly slower per call. |
| `youtube-transcript-api` | Lighter. Faster. Does NOT return stats metadata. Use when you only need text and care about latency. |

If the request omits `backend`, the service uses `DEFAULT_BACKEND` from `.env` (defaults to `yt-dlp`).

## Rate-limit safety

A single in-process lock plus a min-interval throttle (`MIN_INTERVAL_SECONDS`, default 3) serializes requests. This keeps the home IP under YouTube's burst-detection threshold. At 3s/call you can sustain ~20 transcripts per minute without trouble.

If you need to scrape harder, set `PROXY_URL` in `.env` to a residential proxy and the service will route through it.

## Why no YouTube Data API key

The yt-dlp backend pulls all needed metadata (title, channel, views, duration) from YouTube's public page without a key, in the same `extract_info` call that fetches the subtitle track URL. Zero quota, zero key management.

If you need fields yt-dlp doesn't return (like exact comment count or category ID), call the cloud Apify actor instead, which uses the official Data API.

## Wiring into n8n

The n8n workflow `youtube-research-pipeline` (in `private-monorepo/infra/n8n/rag/`) has an HTTP Request node pointing at `http://10.99.0.15:8095/transcribe`. After importing the workflow, no further config needed beyond your existing OpenAI + Qdrant + GitHub credentials.
