# youtube-whisper

GPU transcription sidecar for AgeniusDesk. Downloads a YouTube video's audio
with yt-dlp and transcribes it locally with faster-whisper (large-v3, CUDA).

## Why this exists alongside youtube-transcribe

| Service | Engine | Quality | Cost | When |
|---|---|---|---|---|
| `youtube-transcribe` (8095) | YouTube caption track via yt-dlp | YouTube auto-captions | free | fast, captions exist |
| **`youtube-whisper` (8096)** | **faster-whisper on audio** | **best, punctuation, no caption dependency** | **GPU time** | **default for research; works even with no captions** |

The dashboard's Research tab calls this service first and falls back to the
captions service if the GPU is busy or transcription fails.

## Requirements

- NVIDIA GPU + Docker GPU runtime (Docker Desktop with WSL2 GPU on the dev machine).
- The `agenius-whisper-models` named volume (shared with the one-shot rig at
  `private-monorepo/ops/infra/whisper/`) so the large-v3 weights are reused with
  no re-download.

## Run

```
docker compose --profile whisper up -d youtube-whisper
```

Health check: `curl http://localhost:8096/healthz`

## Use

```
POST http://youtube-whisper:8096/transcribe      # internal compose DNS
Content-Type: application/json

{ "url": "https://youtu.be/ulNsa0sD8N0", "model": "large-v3", "include_segments": true }
```

Returns the same record family as `youtube-transcribe` with
`transcript.backend == "faster-whisper"`.

## Notes

- One transcription runs at a time (serialized lock). Whisper is the bottleneck,
  so serial is honest; it also keeps the home IP under YouTube's burst radar.
- The model loads once per process and stays resident on the GPU.
- First call after a cold start pays the model-load cost (several seconds).
